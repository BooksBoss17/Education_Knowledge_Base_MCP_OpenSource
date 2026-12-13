"""PowerPoint binary paragraph and character runs (MS-PPT 2.9)."""
from __future__ import annotations

import io
import re
from zipfile import ZipFile, BadZipFile
from xml.etree import ElementTree as ET

from ppt_native_draw import EMU, num, fixed
from ppt_native_records import word, dword, unpack, signed, unicode_text
from ppt_native_text import CLEAN, safe_font, text_body, normalize
from ppt_richtext import A,P

PLACEHOLDERS={1:"title",2:"body",3:"title",4:"body",13:"title",14:"body",15:"title",16:"body",
              17:"body",18:"body",19:"body",20:"body",21:"body",22:"body",23:"body",24:"body"}
BASIC=["#FFFFFF","#000000","#808080","#000000","#B2C4DA","#4F81BD","#0000FF","#800080"]


def html_color(raw,scheme):
    kind=raw>>24
    if kind<len(scheme):return scheme[kind]
    return "#"+bytes((raw&255,(raw>>8)&255,(raw>>16)&255)).hex().upper()


def decode_piece(records):
    for rec in records:
        if rec.code==0xfa0:return unicode_text(rec.data)
        if rec.code==0xfa8:return bytes(rec.data).decode("latin1").rstrip("\0")
    return ""


class Cursor:
    def __init__(self,data):
        self.pos=0
        self.data=data

    def u32(self):
        self.pos+=4
        return dword(self.data,self.pos-4)

    def u16(self):
        self.pos+=2
        return word(self.data,self.pos-2)

    def i16(self):
        self.pos+=2
        return unpack("h",self.data,self.pos-2)[0]

    def paragraph(self):
        m=self.u32()
        p={}
        if m&15:
            flags=self.u16()
            if m&1:p["bu"]=bool(flags&1)
        if m&128:p["char"]=self.u16()
        if m&16:p["buFont"]=self.u16()
        if m&64:p["buSize"]=self.i16()
        if m&32:p["buColor"]=self.u32()
        if m&2048:p["align"]={0:"left",1:"center",2:"right",3:"justify",4:"justify"}.get(self.u16(),"left")
        if m&4096:p["spacing"]=self.i16()
        if m&8192:p["before"]=self.i16()
        if m&16384:p["after"]=self.i16()
        if m&256:p["left"]=self.i16()/8
        if m&1024:p["first"]=self.i16()/8
        if m&32768:self.u16()
        if m&0x100000:
            count=self.u16()
            if count>256:raise ValueError("PPT 制表位过多")
            self.pos+=count*4
        if m&0x10000:self.u16()
        if m&0xe0000:self.u16()
        if m&0x200000:self.u16()
        return p

    def character(self):
        m=self.u32()
        c={}
        if m&0xffff:
            flags=self.u16()
            for k,f in ((1,"bold"),(2,"italic"),(4,"underline")):
                if m&k:c[f]=bool(flags&k)
        for flag,name in [(0x10000,"font"),(0x200000,"ea"),(0x400000,"ansi"),(0x800000,"symbol")]:
            if flag&m:
                v=self.u16()
                if v!=65535:c[name]=v
        if m&0x20000:c["size"]=self.u16()
        if m&0x40000:c["color"]=self.u32()
        if m&0x80000:c["shift"]=self.i16()/100
        return c


def master_styles(container):
    styles={}
    if not container:return styles
    for atom in container.children():
        if atom.code!=0xfa3:continue
        cur=Cursor(atom.data)
        para,char={},{}
        for n in range(min(cur.u16(),9)):
            idx=cur.u16() if atom.instance>=5 else n
            para={**para,**cur.paragraph()}
            char={**char,**cur.character()}
            styles[(atom.instance,idx)]=(para,char)
    return styles


def text_ranges(records,n):
    atom=next((rec for rec in records if rec.code==0xfa1),None)
    if not atom:return [(n+1,0,{})],[(n+1,{})]
    cur=Cursor(atom.data)
    paras=[];chars=[]
    end=0
    while end<=n and cur.pos+10<=len(cur.data):
        count=cur.u32()
        if count==0:break
        end+=count
        level=cur.u16()
        paras.append((end,level,cur.paragraph()))
    end=0
    while end<=n and cur.pos+8<=len(cur.data):
        count=cur.u32()
        if not count:break
        end+=count
        chars.append((end,cur.character()))
    return paras or [(n+1,0,{})],chars or [(n+1,{})]


def shape_xml(props):
    data=props.get(937)
    if not isinstance(data,memoryview) or bytes(data[:2])!=b"PK" or len(data)>8*1024**2:return None
    from ppt_native_ooxml import read_xml,active_tree
    try:
        with ZipFile(io.BytesIO(data)) as z:
            part="drs/shapexml.xml"
            if z.getinfo(part).file_size>8*1024**2:return None
            return active_tree(read_xml(z.read(part)))
    except (ET.ParseError,KeyError,ValueError,BadZipFile,OSError):return None


def records_for(sp,outlines):
    box=sp.find(0xf00d)
    if box is None:return []
    recs=list(box.children())
    for rec in recs:
        if rec.code==0xf9e and len(rec.data)>=4:
            index=dword(rec.data)
            if index<len(outlines):return outlines[index]
    return recs


def form_paragraph(p,em,scheme):
    para={"runs":[],"align":p.get("align","left")}
    adjust=p.get("spacing",100)
    if adjust<0:para["linePt"]=-adjust/8
    elif adjust:para["line"]=adjust/100
    for key in ("before","after"):
        v=p.get(key,0)
        if v:para[key]=fixed(v*em/100 if v>=0 else -v/8)
    left=p.get("left",0)
    if p.get("bu"):
        ch=p.get("char",0x2022)
        para["bullet"]={0xf0b7:"•",0xb7:"•",0x6c:"●",0xd8:"➢",0x6e:"▪"}.get(ch,chr(ch) if 32<=ch<0xd800 else "•")
        if "buColor" in p:para["bulletColor"]=html_color(p["buColor"],scheme)
    if left:para["left"]=left
    if "first" in p:para["indent"]=p["first"]-left
    return para


def form_run(c,fonts,scheme):
    ea=fonts.get(c.get("ea")) or fonts.get(c.get("font")) or "宋体"
    latin=fonts.get(c.get("font")) or fonts.get(c.get("ansi")) or ea
    return dict(font=safe_font(ea),latin=safe_font(latin),
                **({"symbol":fonts[c["symbol"]]} if c.get("symbol") in fonts else {}),
                size=max(1,c.get("size",18)),color=html_color(c.get("color",0x01000000),scheme),
                **{k:c[k]for k in ("bold","italic","underline","shift")if k in c})


def formatted_text(records,props,styles,fonts,scheme,theme,extension,warning):
    raw=decode_piece(records)
    if not raw.strip():return None
    unit_count=len(raw.encode("utf-16-le"))//2
    kind=next((dword(r.data)for r in records if r.code==0xf9f and len(r.data)>=4),4)
    try:paragraphs,chars=text_ranges(records,unit_count)
    except ValueError as exc:
        warning("的文本格式记录损坏，沿用母版格式。")
        paragraphs,chars=[(unit_count+1,0,{})],[(unit_count+1,{})]
    doc=dict(version=1,paragraphs=[],native=True,
             insets=[fixed(signed(props.get(n,f*EMU))/EMU)for n,f in zip(range(129,133),(7.2,3.6,7.2,3.6))],
             vertical={0:"top",1:"middle",2:"bottom",3:"top",4:"middle",5:"bottom"}.get(props.get(135,0),"top"),
             wrap=props.get(133,0)!=2)
    char_idx=para_idx=offset=0
    for text in raw.split("\r"):
        while para_idx+1<len(paragraphs) and offset>=paragraphs[para_idx][0]:para_idx+=1
        end,level,local=paragraphs[para_idx]
        basep,basec=styles.get((kind,level),styles.get((kind,0),({},{})))
        paragraph=form_paragraph({**basep,**local},chars[char_idx][1].get("size",basec.get("size",18)),scheme)
        doc["paragraphs"].append(paragraph)
        previous=None
        for ch in text:
            while char_idx+1<len(chars) and offset>=chars[char_idx][0]:char_idx+=1
            offset+=2 if ord(ch)>65535 else 1
            if ch in ("\v","\n"):
                paragraph["runs"].append(dict(kind="break"))
                previous=None
                continue
            if CLEAN.search(ch):continue
            if previous!=char_idx:
                paragraph["runs"].append(dict(kind="text",text="",**form_run({**basec,**chars[char_idx][1]},fonts,scheme)))
                previous=char_idx
            paragraph["runs"][-1]["text"]+=ch
        offset+=1
    # A 2007+ editor may include the original DrawingML shape in the legacy record.
    # Only accept text when the current binary text still agrees with it.
    if extension is not None:
        body=extension.find(P+"txBody")
        if body is not None:
            compact=lambda value:re.sub(r"\s+","",value)
            markup="".join(t.text or "" for t in body.findall(".//"+A+"t"))
            if compact(markup)==compact(raw) and len(markup) and not any(0xF000<=ord(ch)<0xF100 for ch in raw):
                first=next((r for p in doc["paragraphs"]for r in p["runs"] if r.get("text")),None)
                fallback={k:first[k] for k in ("font","latin","size","color","bold") if first and k in first}
                extra=text_body(body,theme,fallback=fallback)
                for a,b in zip(extra["paragraphs"],doc["paragraphs"]):
                    for prop in ("align","left","indent","before","after","line","linePt","bullet"):
                        if prop in b:a.setdefault(prop,b[prop])
                for key in ("vertical","insets","wrap"):
                    extra[key]=doc[key]
                return extra
    return doc
