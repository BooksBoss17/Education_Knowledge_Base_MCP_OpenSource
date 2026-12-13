"""Conservative reader for simple Word 97–2003 text objects embedded in PowerPoint.

Follow the main story's piece table and FKPs. Never search the raw file for strings:
it can contain deleted runs, other stories, and unrelated clipboard contents.
"""
from __future__ import annotations

from bisect import bisect_right
from io import BytesIO
from struct import unpack_from

from ppt_native_text import safe_font

MAX_BYTES=8*1024**2


def _short(data,at):
    return unpack_from("<H",data,at)[0]


def _long(data,at):
    return unpack_from("<I",data,at)[0]


def _range(data,left,size):
    if left<0 or size<0 or left+size>len(data):raise ValueError("Word 对象记录越界")
    return data[left:left+size]


def _fonts(data):
    result={}
    if not data:return result
    n,extra=unpack_from("<HH",data)
    if n>1024:return result
    pos=4
    for i in range(n):
        length=data[pos]+1
        name=_range(data,pos+40,length-40).decode("utf-16-le").split("\0")[0]
        if name:result[i]=safe_font(name)
        pos+=length+extra
    return result


def _format(data,fonts):
    style=dict(font="宋体",latin="Times New Roman",size=12,color="#000000")
    offset=0
    while offset<len(data):
        sprm=_short(data,offset)
        offset+=2
        length=(1,1,2,4,2,2,None,3)[sprm>>13]
        if length is None:
            length=data[offset]
            offset+=1
        raw=_range(data,offset,length)
        offset+=length
        value=int.from_bytes(raw,'little')
        if sprm in (0x083c,0x0800,0x0801,0x0855,0x0802,0x6a09) and value:
            raise ValueError("Word 对象含隐藏、修订或特殊文字")
        if sprm==0x4a43 and 0<value<2000:style["size"]=value/2
        if sprm==0x2a48:style["shift"]={1:.33,2:-.2}.get(value,0)
        if sprm==0x2a3e:style["underline"]=bool(value)
        if sprm==0x6870:style["color"]="#"+raw[:3].hex().upper()
        if sprm in (0x4a4f,0x4a50) and value in fonts:
            style["font" if sprm==0x4a50 else "latin"]=fonts[value]
        if sprm in (0x0835,0x0836):style["bold"if sprm==0x0835 else "italic"]=value in (1,129)
    return style


def _chpx(raw,bte,fonts):
    if len(bte)<12 or len(bte)%8!=4:raise ValueError("Word 字符索引不完整")
    count=(len(bte)-4)//8
    if count>16384:raise ValueError("Word 字符页过多")
    bounds=unpack_from("<"+str(count+1)+"I",bte)
    records=[]
    # Old fast-saves can leave prior FKPs. Only use the indicated FC interval.
    for i in range(count):
        if bounds[i]>=bounds[i+1]:raise ValueError("Word 字符索引冲突")
        page=_range(raw,(_long(bte,4*(count+1+i))&0x3fffff)*512,512)
        n=page[-1]
        if n>101 or not n:raise ValueError("Word 样式数超限")
        fc=unpack_from("<"+str(n+1)+"I",page)
        for j in range(n):
            start,end=max(bounds[i],fc[j]),min(bounds[i+1],fc[j+1])
            if end<=start:continue
            offset=page[4*(n+1)+j]*2
            if records and records[-1][1]>start:raise ValueError("Word 格式范围重叠")
            payload=_range(page,offset+1,page[offset]) if offset else b""
            records.append((start,end,_format(payload,fonts)))
            if len(records)>30000:raise ValueError("Word 文字片段过多")
    return records


def _pieces(clx,count):
    start=0
    while start<len(clx) and clx[start]==1:
        start+=3+_short(clx,start+1)
    if start>=len(clx) or clx[start]!=2:raise ValueError("无有效 Word 段落索引")
    plc=_range(clx,start+5,_long(clx,start+1))
    if len(plc)<16 or len(plc)%12!=4:raise ValueError("Word 字符映射表无效")
    n=(len(plc)-4)//12
    if n>30000 or _long(plc,0)!=0:raise ValueError("Word 字符映射范围异常")
    for i in range(n):
        pos,end=_long(plc,i*4),min(count,_long(plc,i*4+4))
        if pos>=end:raise ValueError("Word 字符位置不连续")
        encoded=_long(plc,4*(n+1)+8*i+2)
        addr=encoded&0x3fffffff
        if encoded&0x40000000:yield addr//2,end-pos,1
        else:yield addr,end-pos,2
        if end==count:return
    raise ValueError("Word 正文不完整")


def paragraphs(data):
    import olefile
    with olefile.OleFileIO(BytesIO(data)) as o:
        if not o.exists("WordDocument"):return []
        def stream(name):
            if not o.exists(name) or o.get_size(name)>MAX_BYTES:raise ValueError("Word 数据流不完整")
            return o.openstream(name).read(MAX_BYTES+1)
        raw=stream("WordDocument")
        flags=_short(raw,10)
        if (_short(raw,0)!=0xa5ec or _short(raw,2)<0xc1 or flags&0x8100 or
            _short(raw,32)!=14 or _short(raw,62)!=22 or _short(raw,152)<93):return []
        table=stream("1Table" if flags&512 else "0Table")
    count=_long(raw,76)
    if not 0<count<=100000:return []
    def part(i):return _range(table,*unpack_from("<II",raw,154+i*8))
    fonts=_fonts(part(15))
    records=_chpx(raw,part(12),fonts)
    starts=[t[0]for t in records]
    result=[{"runs":[]}]
    for addr,size,step in _pieces(part(33),count):
        end=addr+size*step
        while addr<end:
            index=bisect_right(starts,addr)-1
            if index<0 or records[index][1]<=addr:raise ValueError("Word 片段无有效字形")
            _,limit,attrs=records[index]
            stop=min(limit,end)
            value=_range(raw,addr,stop-addr).decode("utf-16-le" if step==2 else "cp1252")
            if any(ord(ch)<32 and ch not in "\t\r\v" for ch in value):
                # Fields, tabs in tables, object markers, etc. must keep their preview.
                return []
            for i,line in enumerate(value.split("\r")):
                if i:result.append(dict(runs=[]))
                for j,span in enumerate(line.split("\v")):
                    if j:result[-1]["runs"].append(dict(kind="break"))
                    if span:result[-1]["runs"].append(dict(attrs,kind="text",text=span))
            addr=stop
            if len(result)>5000:return []
    if result and not result[-1]["runs"]:result.pop()
    return result
