"""Keep only the presentation's own usable, editable EOT faces in its local asset set."""
from __future__ import annotations

import re
import struct
from collections import defaultdict
from zipfile import BadZipFile

from pptx_media import REL

MAX_FACE = 24 * 1024**2
MAX_FONTS = 72 * 1024**2
MAX_COUNT = 24
STYLES={"regular":(False,False),"bold":(True,False),"italic":(False,True),"boldItalic":(True,True)}
NAME=re.compile(r"[\w .()+\-\u3000-\u9fff]{1,128}\Z")


def embedding(raw):
    """Validate the bounded EOT metadata. Preserve the original compressed bytes."""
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


def retain(reader, document):
    fonts=reader.root.find("{*}embeddedFontLst")
    if fonts is None:return
    usage=font_usage(document)
    faces=[];seen=set();total=0
    for item in fonts:
        font=item.find("{*}font")
        name=font.get("typeface","") if font is not None else ""
        if name not in usage:continue
        if not NAME.fullmatch(name):continue
        slots={style:reader.path(reader.main,node.get("{"+REL+"}id"))
               for k,style in STYLES.items() if (node:=item.find("{*}"+k)) is not None}
        for bold,italic in sorted(usage[name]):
            style=next((s for s in ((bold,italic),(bold,False),(False,italic),(False,False)) if slots.get(s)),None)
            if style is None or (name,style) in seen:continue
            seen.add((name,style));path=slots[style]
            if (len(faces)>=MAX_COUNT or not path.lower().endswith(".fntdata") or
                    reader.archive.getinfo(path).file_size>min(MAX_FACE,MAX_FONTS-total)):
                reader.messages.add("部分嵌入字体超出可用范围，放映时使用本机或随附字体。")
                continue
            try:
                raw=reader.data(path,MAX_FACE)
                if not embedding(raw):raise ValueError("unsupported embedded font")
            except (ValueError,OSError,EOFError,BadZipFile,struct.error):
                reader.messages.add("部分字体未获可编辑嵌入许可或读取失败，已保留原字体名称与替代字体。")
                continue
            asset=reader.assets.put("application/octet-stream",raw)
            faces.append(dict(family=name,bold=style[0],italic=style[1],asset=asset))
            total+=len(raw)
    if faces:document["pptFonts"]=faces
