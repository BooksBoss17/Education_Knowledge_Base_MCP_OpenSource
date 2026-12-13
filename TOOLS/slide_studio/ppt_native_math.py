"""Formula records -> Office Math, without a LaTeX string round trip.

Keep one source per equation. Empty slots, broken glyphs and unknown templates
must revert to the original preview rather than assert an editable equation.
"""
from __future__ import annotations

import io
import struct
import re
from xml.etree import ElementTree as ET

from equations import NS, tag, run, fraction, radical
from richtext import math_root

M="{"+NS+"}"
MAX_PAYLOAD=8*1024**2
REQUIRED={"f":("num","den"), "sSub":("e","sub"),"sSup":("e","sup"),
          "sSubSup":("e","sub","sup"),"rad":("e",),"bar":("e",),"acc":("e",),
          "limLow":("e","lim"),"limUpp":("e","lim")}
UNREADABLE=re.compile(r"[\x00-\x08\x0b-\x1f\ufffd\ufffe\uffff\ud800-\udfff]")


def verified(xml):
    root=math_root(xml)
    def visible(node):
        return any((j.text or "").strip() for j in node.iter(M+"t"))
    if not visible(root):raise ValueError("空公式")
    for node in root.iter():
        name=node.tag.removeprefix(M)
        if name=="t" and UNREADABLE.search(node.text or ""):raise ValueError("公式中有不可读字符")
        for field in REQUIRED.get(name,()):
            values=node.findall(M+field)
            if len(values)!=1 or not visible(values[0]):raise ValueError("公式有空槽位 "+name+"/"+field)
    return xml


def equation_stream(data):
    """Ignore OLE container padding and unrelated storage streams."""
    if not 0<len(data)<=MAX_PAYLOAD:return None
    import olefile
    with olefile.OleFileIO(io.BytesIO(data))as ole:
        stream=next((name for name in ("Equation Native","EquationNative","Equation") if ole.exists(name)),None)
        if not stream or ole.get_size(stream)>MAX_PAYLOAD:return None
        raw=ole.openstream(stream).read(MAX_PAYLOAD+1)
    if len(raw)>=28 and raw[:2]==b"\x1c\0":
        size=struct.unpack_from("<I",raw,8)[0]
        if size>len(raw)-28:raise ValueError("公式流不完整")
        raw=raw[28:28+size] if size else raw[28:]
    if not raw or raw[0] not in (3,5):return None
    return raw


class V3:
    """MTEF 3 has a packed tag: xfAUTO is 1, xfEMBELL is 2 (not version 5 flags)."""
    def __init__(self,data):
        self.data=data
        self.pos=5
        self.budget=30000

    def read(self,n=1):
        if n<0 or self.pos+n>len(self.data):raise ValueError("旧公式记录截断")
        a=self.pos
        self.pos+=n
        return self.data[a:self.pos]

    def byte(self):
        return self.read()[0]

    def ruler(self):
        self.read(3*self.byte())

    def rows(self,depth=0):
        if depth>50:raise ValueError("旧公式嵌套过深")
        result=[]
        while self.pos<len(self.data):
            self.budget-=1
            if self.budget<0:raise ValueError("旧公式记录过多")
            flags=self.byte()
            kind=flags&15
            opt=flags>>4
            if not kind:return result
            if opt&8 and self.read(2)==b"\x80\x80":self.read(4)
            if kind==1:
                if opt&4:self.read(2)
                if opt&2:
                    if self.byte()!=7:raise ValueError("旧公式制表位无效")
                    self.ruler()
                result.append(dict(type="line",objects=[] if opt&1 else self.rows(depth+1)))
            elif kind==2:
                font,code=struct.unpack("<BH",self.read(3))
                entry=dict(type="char",typeface=font-128,mt_code_value=hex(code))
                if opt&2:entry["embellishment_list"]=self.rows(depth+1)
                result.append(entry)
            elif kind==3:
                sel,variation,styles=self.read(3)
                names=("ANGLE","PAREN","BRACE","BRACK","BAR","DBAR","FLOOR","CEILING",
                       "LBLB","RBRB","RBLB","LBRP","LPRB","ROOT","FRACT","SCRIPT","UBAR","OBAR",
                       "LARROW","RARROW","BARROW")
                if sel>=len(names) and sel not in (41,44,46,47):raise ValueError("未支持的旧公式模板")
                name=names[sel] if sel<len(names) else {41:"FRACT",44:"SCRIPT",46:"LARROW",47:"RARROW"}[sel]
                if name=="SCRIPT":name={0:"SUP",1:"SUB",2:"SUBSUP"}.get(variation,"SCRIPT")
                result.append(dict(type="tmpl",selector="tm"+name,variation_code=variation,
                                   subobjects=self.rows(depth+1)))
            elif kind==4:
                self.read(2)
                if opt&2:
                    if self.byte()!=7:raise ValueError("旧公式制表位无效")
                    self.ruler()
                result.append(dict(type="pile",lines=self.rows(depth+1)))
            elif kind==5:
                self.read(3)
                m,n=self.read(2)
                self.read((m+4)//4+(n+4)//4)
                result.append(dict(type="matrix",rows=m,cols=n,cells=self.rows(depth+1)))
            elif kind==6:result.append(dict(type="embell",embell_code=self.byte()))
            elif kind==7:self.ruler()
            elif kind==8:
                self.read(2)
                end=self.data.find(b"\x00",self.pos)
                if end<0:raise ValueError("旧公式字库不完整")
                self.pos=end+1
            elif kind==9:
                size=self.byte()
                self.read(2 if size==101 else 3 if size==100 else 1)
            elif kind>14:raise ValueError("未支持的旧公式记录")
        if depth:raise ValueError("旧公式缺少终止记录")
        return result


def tree(payload):
    if not payload or len(payload)<6 or len(payload)>MAX_PAYLOAD:raise ValueError("无效公式记录")
    if payload[0]==3:
        reader=V3(payload)
        data=reader.rows()
        if any(payload[reader.pos:]):raise ValueError("旧公式残留未读取记录")
        return data
    if payload[0]!=5:raise ValueError("未支持的 MTEF 版本")
    from keye_mtef.stream import ByteStream
    from keye_mtef.records5 import parse_equation
    from keye_mtef.mathml import _skip_stream_header
    data=ByteStream(payload)
    _skip_stream_header(data,5)
    parsed=parse_equation(data)
    if data.remaining and any(payload[-data.remaining:]):raise ValueError("公式残留未读取记录")
    return [parsed["equation"]] if parsed and parsed.get("equation") else []


def attr(name,value):
    el=tag(name)
    el.set(M+"val",value)
    return el


def accent(name,base,mark):
    return tag(name,tag(name+"Pr",attr("pos" if name=="bar" else "chr",mark)),tag("e",*base))


def script(elements,lower,upper):
    if not elements or not (lower or upper):raise ValueError("上下标缺少基底或操作数")
    base=elements.pop()
    # Consecutive complementary scripts in MTEF share the same base.
    if base.tag==M+"sSub" and not lower:
        lower=list(base.find(M+"sub"))
        body=base.find(M+"e")
    elif base.tag==M+"sSup" and not upper:
        upper=list(base.find(M+"sup"))
        body=base.find(M+"e")
    else:body=tag("e",base)
    args=[body]
    if lower:args.append(tag("sub",*lower))
    if upper:args.append(tag("sup",*upper))
    elements.append(tag("sSubSup" if lower and upper else "sSub" if lower else "sSup",*args))


def glyph(record):
    code=int(record["mt_code_value"],16)
    c=chr(code)
    if UNREADABLE.search(c) or 0xe000<=code<0xf900:
        raise ValueError("未能确认公式字符")
    node=run(c)
    if c.isspace():node[0].set("{http://www.w3.org/XML/1998/namespace}space","preserve")
    return node


def render(entries,depth=0):
    if depth>55:raise ValueError("公式层数过多")
    output=[]
    def child(seq):return render(seq,depth+1)
    for item in entries:
        kind=item["type"]
        if kind=="char":
            output.append(glyph(item))
            for symbol in item.get("embellishment_list",[]):
                mark=symbol.get("embell_code")
                if mark in (5,6,18):script(output,[],[run({5:"′",6:"″",18:"‴"}[mark])])
                elif mark==17:output.append(accent("bar",[output.pop()],"top"))
                elif mark in (2,3,4,8,9,11,12,13,14,15,19):
                    value={2:"̇",3:"̈",4:"⃛",8:"̃",9:"̂",11:"→",12:"←",13:"↔",14:"⇀",15:"↼",19:"⌢"}[mark]
                    output.append(accent("acc",[output.pop()],value))
                else:raise ValueError("未支持的公式修饰符")
        elif kind=="line":output.extend(child(item.get("objects",[])))
        elif kind=="pile":
            rows=[child([v])for v in item.get("lines",[]) if v.get("type")=="line"]
            if len(rows)==1:output.extend(rows[0])
            else:output.append(tag("eqArr",*(tag("e",*r)for r in rows)))
        elif kind=="matrix":
            rows,cols=item["rows"],item["cols"]
            cells=[tag("e",*child([v]))for v in item["cells"]if v['type']=='line']
            if not (rows and cols and len(cells)==rows*cols):raise ValueError("公式矩阵不完整")
            output.append(tag("m",*(tag("mr",*cells[k:k+cols]) for k in range(0,len(cells),cols))))
        elif kind=="tmpl":
            name=item["selector"]
            content=item.get("subobjects",[])
            slots=[child([v]) for v in content if v["type"] in ("line","pile","matrix")]
            tokens=[glyph(v) for v in content if v["type"]=="char"]
            if not slots:raise ValueError("公式模板无操作数")
            first=slots[0]
            second=slots[1] if len(slots)>1 else []
            if name in ("tmSUB","tmSUP","tmSUBSUP"):
                # A pair of explicit empty slots carries no visible symbol. Never
                # take the next term as the missing operand. A script nested alone
                # inside a script slot may store the glyph in a zero-base wrapper.
                if not first and not second:continue
                if not output and depth>1 and len(entries)==1 and bool(first)!=bool(second):
                    output.extend(first or second)
                    continue
                if name=="tmSUB":script(output,first or second,[])
                elif name=="tmSUP":script(output,[],second or first)
                else:script(output,first,second)
            elif name=="tmFRACT":output.append(fraction(first,second))
            elif name=="tmROOT":output.append(radical(first,second))
            elif name in ("tmOBAR","tmUBAR"):output.append(accent("bar",first,"top" if name=="tmOBAR" else "bot"))
            elif name in ("tmARROW","tmLARROW","tmRARROW","tmBARROW"):
                operator=tokens[0] if tokens else run({"tmRARROW":"→","tmLARROW":"←","tmBARROW":"↔"}.get(name,"→"))
                if first:operator=tag("limUpp",tag("e",operator),tag("lim",*first))
                if second:operator=tag("limLow",tag("e",operator),tag("lim",*second))
                output.append(operator)
            elif name in ("tmANGLE","tmPAREN","tmBRACE","tmBRACK","tmBAR","tmDBAR","tmFLOOR","tmCEILING"):
                marks={"tmANGLE":"⟨⟩","tmPAREN":"()","tmBRACE":"{}","tmBRACK":"[]",
                       "tmBAR":"||","tmDBAR":"‖‖","tmFLOOR":"⌊⌋","tmCEILING":"⌈⌉"}[name]
                left,right=marks
                if len(tokens)==1:
                    which=tokens[0][0].text
                    if which==left:right=""
                    elif which==right:left=""
                output.append(tag("d",tag("dPr",attr("begChr",left),attr("endChr",right)),tag("e",*first)))
            else:raise ValueError("未支持的公式模板 "+name)
        elif kind not in {"size","font","font_style_def","font_def","color","color_def",
                          "full","sub","sub2","sym","subsym","end","encoding_def"}:
            raise ValueError("未支持的公式记录 "+kind)
    return output


def from_payload(payload):
    objects=render(tree(payload))
    return verified(ET.tostring(tag("oMath",*objects),encoding="unicode"))
