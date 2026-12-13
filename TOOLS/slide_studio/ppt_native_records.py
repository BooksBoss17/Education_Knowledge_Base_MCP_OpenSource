"""Bounded record access and live edit resolution for PowerPoint 97–2003 files."""
from __future__ import annotations
import struct
import zlib
from dataclasses import dataclass
from functools import lru_cache

from deck import check

HEADER=struct.Struct("<HHI")


def unpack(fmt,b,offset=0):
    try:return struct.unpack_from("<"+fmt,b,offset)
    except struct.error as exc:raise ValueError("PPT 记录长度无效") from exc


def dword(b,p=0):
    return unpack("I",b,p)[0]


def signed(v):
    return v-(1<<32) if v>=1<<31 else v


def word(b,p=0):
    return unpack("H",b,p)[0]


def unicode_text(b):
    return bytes(b).decode("utf-16-le","replace").rstrip("\0")


def inflate(b,cap):
    decoder=zlib.decompressobj()
    payload=decoder.decompress(b,cap+1)
    check(len(payload)<=cap and decoder.eof,"嵌入的数据被截断或过大")
    return payload


@dataclass(frozen=True)
class Record:
    code: int
    instance: int
    data: memoryview
    version: int
    offset: int

    def children(self):
        return records(self.data)

    def find(self,code):
        return next((x for x in self.children() if x.code==code),None)

    def descend(self, code, depth=0):
        check(depth<=64,"PPT 层次过深")
        for r in self.children():
            if r.code==code:yield r
            if r.version==15 and r.code!=code:
                yield from r.descend(code,depth+1)


def record(blob,p):
    if not 0<=p<=len(blob)-HEADER.size:raise ValueError("PPT 记录位置无效")
    flags,typ,size=HEADER.unpack_from(blob,p)
    end=p+HEADER.size+size
    if end>len(blob):raise ValueError("PPT 记录不完整")
    return Record(typ,flags>>4,memoryview(blob)[p+8:end],flags&15,p)


def records(data):
    pos=0
    while pos+8<=len(data):
        r=record(data,pos)
        yield r
        pos+=8+len(r.data)


def persist(blob,current):
    """Newest persisted value wins. Ignore orphaned slide records from earlier saves."""
    check(len(current)>=20 and word(current,2)==0xFF6,"PPT 当前用户记录不完整")
    check(dword(current,12)!=0xf3d1c4df,"请先解除 PPT 的密码保护")
    start=dword(current,16)
    table={}
    doc_id=None
    seen=set()
    while start:
        check(start not in seen and len(seen)<10000,"PPT 保存链无效")
        seen.add(start)
        edit=record(blob,start)
        check(edit.code==0xff5 and len(edit.data)>=28,"PPT 编辑记录无效")
        if doc_id is None:
            doc_id=dword(edit.data,16)
            check(len(edit.data)<32 or not dword(edit.data,28),"请先解除 PPT 的密码保护")
        directory=record(blob,dword(edit.data,12))
        check(directory.code in (0x1771,0x1772),"PPT 持久对象目录无效")
        pos=0
        while pos<len(directory.data):
            h=dword(directory.data,pos)
            first,count=h&0xfffff,h>>20
            pos+=4
            check(first and count and pos+4*count<=len(directory.data),"PPT 持久对象引用不完整")
            for index in range(count):
                table.setdefault(first+index,dword(directory.data,pos+index*4))
            pos+=4*count
        start=dword(edit.data,8)
    check(doc_id in table,"未找到 PPT 主文档")
    doc=record(blob,table[doc_id])
    check(doc.code==0x3e8,"PPT 主文档记录无效")
    return doc,table


def text_sections(entries):
    groups=[]
    for entry in entries:
        if entry.code==0xf9f:groups.append([])
        if groups:groups[-1].append(entry)
    return groups


def slide_lists(doc,blob,table):
    results={0:[],1:[],2:[]}
    for section in doc.children():
        if section.code!=0xff0 or section.instance not in results:continue
        rows=[]
        for atom in section.children():
            if atom.code==0x3f3:
                ref,_,_,uid=unpack("4I",atom.data)
                check(ref in table,"幻灯片目录引用不存在")
                rows.append((uid,record(blob,table[ref]),[]))
            elif rows:
                rows[-1][2].append(atom)
        for uid,slide,entries in rows:
            results[section.instance].append((uid,slide,text_sections(entries)))
    return results


def properties(shape):
    """Decode OfficeArt FOPT records, retaining complex properties as bounded views."""
    props={}
    for r in shape.children():
        if r.code not in (0xf00b,0xf121,0xf122):continue
        pos=r.instance*6
        check(pos<=len(r.data),"OfficeArt 属性表无效")
        for i in range(r.instance):
            code,value=unpack("HI",r.data,6*i)
            key=code&0x3fff
            if code&0x8000:
                # Some array properties omit the six-byte array header in op.
                n=value
                if key in (325,326,337,341,342,343,407,463) and pos+6<=len(r.data):
                    length,allocation,step=unpack("HHH",r.data,pos)
                    step=(65536-step)//4 if step>0x7fff else step
                    if length*step==value and step:n+=6
                if pos+n>len(r.data):break
                props[key]=r.data[pos:pos+n]
                pos+=n
            else:props[key]=value
    return props


def bit(props, index, mask, default):
    val=props.get(index,0)
    return bool(val&mask) if isinstance(val,int) and val&(mask<<16) else default


def image_record(blip):
    """Skip UID fields and extract the BLIP as a DIB, raster, or Office metafile."""
    n=32 if (blip.instance&1) else 16
    if blip.code in (0xf01a,0xf01b,0xf01c):
        raw=blip.data[n:]
        size=dword(raw)
        check(len(raw)>=34 and size<=128*1024**2,"矢量图尺寸不受支持")
        data=raw[34:34+dword(raw,28)]
        if raw[32]==0:data=inflate(data,size)
        if blip.code==0xf01b and bytes(data[:4])!=b"\xd7\xcd\xc6\x9a":
            left,top,right,bottom=unpack("iiii",raw,4)
            bounds=[max(-32768,min(32767,x)) for x in (left,top,right,bottom)]
            emu=max(1,unpack("i",raw,20)[0])
            inch=max(1,min(65535,round(914400*max(1,right-left)/emu)))
            place=struct.pack("<IH4hHI",0x9ac6cdd7,0,*bounds,inch,0)
            checksum=0
            for v in struct.unpack("<10H",place):checksum^=v
            data=place+struct.pack("<H",checksum)+bytes(data)
        return bytes(data)
    if blip.code in (0xf01d,0xf01e,0xf01f,0xf029,0xf02a):
        return bytes(blip.data[n+1:])
    raise ValueError("未知 OfficeArt 图片类型")


class Streams:
    def __init__(self,path):
        try:
            import olefile
        except ImportError as exc:
            raise ValueError("缺少内置的 PPT 复合文件读取组件") from exc
        with olefile.OleFileIO(str(path)) as ole:
            check(not ole.exists("EncryptedPackage") and not ole.exists("EncryptionInfo"),
                  "请先解除演示文稿的密码保护")
            check(ole.exists("PowerPoint Document") and ole.exists("Current User"),"不是可读取的二进制 PPT 文件")
            def read(name,limit):
                check(ole.get_size(name)<=limit,"PPT 数据流过大")
                return ole.openstream(name).read()
            current=read("Current User",1024*1024)
            self.doc_blob=read("PowerPoint Document",512*1024**2)
            self.pic_blob=read("Pictures",1024**3) if ole.exists("Pictures") else b""
        self.doc,self.lookup=persist(self.doc_blob,current)
        self.lists=slide_lists(self.doc,self.doc_blob,self.lookup)
        self.assets=[]
        drawing=self.doc.find(0x40b)
        if drawing:
            self.assets=list(drawing.descend(0xf007))
        self.embedded={}
        for container in self.doc.descend(0xfc3):
            if len(container.data)>=24:
                self.embedded[dword(container.data,8)]=dword(container.data,16)

    def image(self,number):
        check(1<=number<=len(self.assets),"PPT 图片索引无效")
        bse=self.assets[number-1].data
        offset=dword(bse,28)
        if offset==0xffffffff:
            ref=record(bse,36+bse[33])
        else:ref=record(self.pic_blob,offset)
        return image_record(ref)

    def ole_data(self,object_id):
        ref=self.embedded.get(object_id)
        if ref not in self.lookup:return None
        item=record(self.doc_blob,self.lookup[ref])
        if item.code!=0x1011 or len(item.data)>8*1024**2:return None
        if not item.instance:return bytes(item.data)
        size=dword(item.data)
        return inflate(item.data[4:],size) if 0<size<=8*1024**2 else None
