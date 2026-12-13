"""Recover version 3 Equation Editor records where there is no root equation slot."""
import re
import struct
from xml.etree import ElementTree as ET


SYMBOL=dict(zip("ABGDEZHQIKLMNXOPRSTUFCYWabgdezhqiklmnxoprstufcyw",
                "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩαβγδεζηθικλμνξοπρστυφχψω"))
SYMBOL.update({"-":"−","·":"•","´":"×","¸":"÷","£":"≤","³":"≥","±":"±","¹":"≠","¥":"∞","¶":"∂","Ö":"√","p":"π","j":"ϕ","J":"ϑ","v":"ϖ"})


def _unambiguous_runs(values):
    """Accept only simple, ordered WMF text spans with at most one level of scripts."""
    if not values or len(values)>256:return None
    height=max(v[2] for v in values)
    rows=[v[1] for v in values if v[2]==height]
    if len(set(rows))!=1 or height<=0:return None
    baseline=rows[0]
    if len({v[0]for v in values})<len(values):return None
    doc=ET.Element("math",{"xmlns":"http://www.w3.org/1998/Math/MathML"})
    row=ET.SubElement(doc,"mrow")
    for x,y,sz,s in sorted(values):
        if not s or len(s)>256 or not s.isprintable():return None
        token=ET.Element("mn" if s.isdecimal() else "mi" if s.isalpha() else "mo")
        token.text=s
        if sz<.86*height and .1*height<=abs(y-baseline)<=height and len(row):
            base=row[-1]
            if base.tag.startswith("ms"):return None
            row.remove(base)
            scripted=ET.SubElement(row,"msub" if y>baseline else "msup")
            scripted.extend((base,token))
        elif abs(y-baseline)<=.08*height:row.append(token)
        else:return None
    return ET.tostring(doc,encoding="unicode")


def from_metafile(data):
    """Recover the stored MathType comment, or simple vector text commands. No OCR."""
    from equations import office_math
    from ppt_native_math import verified,from_payload
    if not data or len(data)>8*1024**2 or not (b"MathType" in data or b"AppsMFCC" in data):return None
    chunks={}
    payloads=[]
    start=22 if data[:4]==bytes.fromhex("d7cdc69a") else 0
    if len(data)<start+18 or data[start+2:start+4]!=b"\x09\x00":return None
    offset=start+18
    current=None
    fonts={}
    values=[]
    point=None
    complex_drawing=False
    while offset+6<=len(data):
        units,kind=struct.unpack_from("<IH",data,offset)
        end=offset+units*2
        if units<3 or end>len(data):return None
        record=data[offset+6:end];offset=end
        if kind==0:break
        if kind==0x626 and len(record)>=4 and record[:2]==b"\x0f\x00":
            n=struct.unpack_from("<H",record,2)[0]
            if n>len(record)-4:return None
            comment=record[4:4+n]
            if comment.startswith(b"AppsMFCC") and n>=19:
                _,total,count=struct.unpack_from("<HII",comment,8)
                end_name=comment.find(b"\0",18,530)
                if end_name>18 and 0<count<=n-end_name-1 and count<=total<=8*1024**2:
                    app=comment[18:end_name]
                    parts=chunks.setdefault((app,total),bytearray())
                    if len(parts)+count<=total:parts.extend(comment[end_name+1:end_name+1+count])
                    if len(parts)==total:payloads.append(bytes(parts))
            elif b"MathType"in comment:
                off=comment.find(b"UU",comment.index(b"MathType")+8)
                if off>=0 and off+4<=n:
                    length=struct.unpack_from("<H",comment,off+2)[0]
                    if 0<length<=n-off-4:payloads.append(comment[off+4:off+4+length])
        if kind in (0x213,0x324,0x325,0x418,0x41b,0x817,0x830):complex_drawing=True
        if kind==0x214 and len(record)>=4:point=struct.unpack_from("<hh",record)
        if kind in (0x2fb,0x2fa,0x2fc,0x6ff,0xf7,0x142,0x1f9):
            if len(fonts)>512:return None
            slot=next(n for n in range(len(fonts)+1) if n not in fonts)
            font=None
            if kind==0x2fb and len(record)>=18:
                name=record[18:].split(b"\0")[0].lower()
                font=(abs(struct.unpack_from("<h",record)[0]),name,record[13])
            fonts[slot]=font
        if kind in (0x12d,0x1f0) and len(record)>=2:
            slot=struct.unpack_from("<H",record)[0]
            if kind==0x1f0:fonts.pop(slot,None)
            elif fonts.get(slot):current=fonts[slot]
        if kind==0xa32 and len(record)>=8:
            if current is None:return None
            y,x,n,flags=struct.unpack_from("<hhHH",record)
            if not (x or y) and point is not None:y,x=point
            pos=16 if flags&6 else 8
            if not 0<n<=256 or pos+n>len(record):return None
            sz,face,charset=current
            s=record[pos:pos+n].decode("latin1")
            if face==b"symbol":
                if any(ch.isalpha() and ch not in SYMBOL for ch in s):return None
                s="".join(SYMBOL.get(ch,ch) for ch in s)
            elif not s.isascii() or charset not in (0,1):return None
            values.append((x,y,sz,s))
    for payload in payloads:
        if payload[:1] in (b"\x03",b"\x05"):
            try:return from_payload(payload),"metafile-mtef"
            except (ImportError, ValueError, RecursionError, IndexError, KeyError, TypeError, struct.error, OverflowError):
                continue
        for coding in ("utf-8","utf-16-le","utf-16-be"):
            try:
                markup=payload.decode(coding)
                found=re.search(r"<(?P<ns>(?:[A-Za-z_][.\w-]*:)?)math(?=[\s>])",markup)
                if not found:continue
                close="</"+found.group("ns")+"math>"
                last=markup.find(close,found.end())
                if last<0:continue
                text=markup[found.start():last+len(close)]
                if len(text)>200000 or "<!" in text:continue
                node=ET.fromstring(text)
                if not any(x.tag.rsplit("}",1)[-1] in ("mi","mo","mn","mtext") and
                           (x.text or "").strip() for x in node.iter()):continue
                return verified(office_math(text)),"metafile-mathml"
            except (UnicodeError,ET.ParseError,ValueError,RecursionError):continue
    if not complex_drawing and b"MathType" in data:
        text=_unambiguous_runs(values)
        if text:return verified(office_math(text)),"metafile-text"
    return None
