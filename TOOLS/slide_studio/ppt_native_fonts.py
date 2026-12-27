"""Compatibility checks for existing EOT assets and import diagnostics."""
from __future__ import annotations

import struct
from collections import defaultdict


MAX_FACE = 24 * 1024**2


def embedding(raw):
    """Validate legacy EOT flags. They are not a license for new imports."""
    if len(raw)<96 or len(raw)>MAX_FACE:return False
    size,length,version,flags=struct.unpack_from("<IIII",raw)
    permission,magic=struct.unpack_from("<HH",raw,32)
    if (magic!=0x504c or size!=len(raw) or not 0<length<size-80 or
            version not in (0x10000,0x20001,0x20002) or flags not in (0,1,4,5) or
            permission not in (0,8,256,264) or (permission&256 and flags&1)):
        return False
    stop=size-length
    at=80
    for i in range(4 if version==0x10000 else 5):
        if at+4>stop:return False
        n=struct.unpack_from("<H",raw,at+2)[0];at+=4
        if n%2 or n>4096 or at+n>stop:return False
        # No external origin binding, no encrypted or preview-only fonts.
        if i==4 and raw[at:at+n].strip(b"\0"):return False
        at+=n
    return True


def font_usage(document):
    used=defaultdict(set)
    for page in document["slides"].values():
        for shape in page["elements"].values():
            for line in shape.get("richText",{}).get("paragraphs",[]):
                for part in line["runs"]:
                    if part.get("kind")!="text":continue
                    text=part["text"].strip()
                    if not text:continue
                    style=bool(part.get("bold",shape["bold"])),bool(part.get("italic"))
                    if any(ord(ch)>255 for ch in text):
                        used[part.get("font") or shape["font"]].add(style)
                    if any(ord(ch)<=255 for ch in text):
                        used[part.get("latin") or part.get("font") or shape["font"]].add(style)
    return used
