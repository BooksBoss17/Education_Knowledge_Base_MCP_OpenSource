"""Read editable paragraphs and Office Math inside a Word object without OLE activation."""
from __future__ import annotations

import io
import re
import struct
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from equations import fraction, radical, run, tag
from ppt_native_draw import num
from ppt_native_math import verified
from ppt_native_text import apply_text, safe_font
from richtext import xml

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
MAX_PART = 8*1024**2


def _arguments(text, start):
    # A comma in a nested fraction or a literal pair of parentheses belongs
    # to that expression. Some Office locales use a semicolon instead.
    args, level = [], 0
    for pos in range(start,len(text)):
        ch=text[pos]
        if ch=="(":
            level+=1
        elif ch==")" and level:
            level-=1
        elif not level and ch in ",;)":
            args.append(text[start:pos].strip())
            if ch==")":
                return args, pos+1
            start=pos+1
    raise ValueError("未结束的 EQ 域")


def _expression(text,depth=0):
    if depth>24 or not text:
        raise ValueError("EQ 域层次过多或内容为空")
    out=[]
    pos=0
    while pos<len(text):
        slash=text.find("\\",pos)
        if slash<0:
            out.append(run(text[pos:]))
            break
        if slash>pos:out.append(run(text[pos:slash]))
        token=re.match(r"\\([fr])\s*\(",text[slash:],re.I)
        if token is None:raise ValueError("不支持的 EQ 指令")
        args,pos=_arguments(text,slash+token.end())
        if token[1].lower()=="f" and len(args)==2:
            out.append(fraction(_expression(args[0],depth+1),_expression(args[1],depth+1)))
        elif token[1].lower()=="r" and len(args) in (1,2):
            degree=_expression(args[0],depth+1) if len(args)==2 and args[0] else ()
            out.append(radical(_expression(args[-1],depth+1),degree))
        else:raise ValueError("EQ 参数个数不符")
    return out


def equation_field(instruction):
    if len(instruction)>16000:raise ValueError("EQ 域过长")
    code=re.fullmatch(r"\s*eq\b\s*(.*?)\s*",instruction,re.I|re.S)
    if not code or "\\" not in code[1]:raise ValueError("非公式域")
    return verified(xml(tag("oMath",*_expression(code[1]))))


def _attr(node,key,default=""):
    if node is None:return default
    item=node.find(W+key)
    return item.get(W+"val","1") if item is not None else default


def _style(props,style):
    result=style.copy()
    if props is None:return result
    fonts=props.find(W+"rFonts")
    if fonts is not None:
        for key,name in (("ascii","latin"),("eastAsia","font")):
            if fonts.get(W+key):result[name]=safe_font(fonts.get(W+key))
    color=_attr(props,"color")
    if re.fullmatch("[0-9a-fA-F]{6}",color):result["color"]="#"+color
    for key,name in (("b","bold"),("i","italic"),("u","underline")):
        value=_attr(props,key)
        if value:result[name]=value not in ("0","false","off","none")
    align=_attr(props,"vertAlign")
    if align:result["shift"]={"superscript":.33,"subscript":-.2}.get(align,0)
    if _attr(props,"sz"):result["size"]=num(_attr(props,"sz"),24,2,2000)/2
    return result


def _paragraph(p):
    props=p.find(W+"pPr")
    defaults=_style(p.find(W+"pPr/"+W+"rPr"),dict(font="宋体",latin="Times New Roman",size=12,color="#000000"))
    item=dict(runs=[],align={"right":"right","center":"center","both":"justify"}.get(_attr(props,"jc"),"left"))
    tabs=[num(t.get(W+"pos"))/20 for t in p.findall("./"+W+"pPr/"+W+"tabs/"+W+"tab")]
    item["tabSize"]=next((v for v in tabs if v>0),36)
    spacing=p.find("./"+W+"pPr/"+W+"spacing")
    if spacing is not None:
        item["before"]=num(spacing.get(W+"before"))/20
        item["after"]=num(spacing.get(W+"after"))/20
        if spacing.get(W+"lineRule","auto")=="auto":
            item["line"]=num(spacing.get(W+"line"),240)/240
    runs=item["runs"]
    field=None
    field_style=None
    for child in p:
        if child.tag in (W+"pPr",W+"bookmarkStart",W+"bookmarkEnd",W+"proofErr"):continue
        if child.tag in (M+"oMath",M+"oMathPara"):
            if field is not None:raise ValueError("嵌套域暂不支持")
            runs.append(dict(defaults,kind="math",omml=verified(xml(child)),wordSource="omml"))
            continue
        if child.tag!=W+"r":raise ValueError("复杂 Word 内容沿用预览")
        style=_style(child.find(W+"rPr"),defaults)
        if _attr(child.find(W+"rPr"),"vanish") in ("true","1","on"):raise ValueError("隐藏文字沿用预览")
        for t in child:
            if t.tag==W+"rPr":continue
            if t.tag==W+"fldChar":
                state=t.get(W+"fldCharType")
                if state=="begin" and field is None:field,field_style=[],style
                elif state=="end" and field is not None:
                    runs.append(dict(field_style,kind="math",omml=equation_field("".join(field)),wordSource="eq"))
                    field=None
                elif state!="separate" or field is None:raise ValueError("复杂域沿用预览")
            elif field is not None:
                if t.tag==W+"instrText":field.append(t.text or "")
            elif t.tag==W+"t" and t.text:runs.append(dict(style,kind="text",text=t.text))
            elif t.tag==W+"tab":runs.append(dict(style,kind="text",text="\t"))
            elif t.tag in (W+"br", W+"cr"):runs.append(dict(kind="break"))
            elif t.tag!=W+"t":raise ValueError("Word 内含非文本对象")
    if field is not None:raise ValueError("域不完整")
    return item


def _docx(data):
    from ppt_native_ooxml import read_xml
    with ZipFile(io.BytesIO(data)) as z:
        if len(z.infolist())>4096 or z.getinfo("word/document.xml").file_size>MAX_PART:
            raise ValueError("嵌入 Word 文档过大")
        root=read_xml(z.read("word/document.xml"))
    body=root.find(W+"body")
    if body is None or len(body)>5000 or any(x.tag not in (W+"p",W+"sectPr") for x in body):
        raise ValueError("复杂 Word 对象")
    return [_paragraph(p) for p in body.findall(W+"p")]


def attach(obj, data):
    """Populate only after a complete successful projection. Keep the original skin."""
    if not (0<len(data)<=MAX_PART):return False
    try:
        binary=data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
        if binary:
            from ppt_native_doc import paragraphs as read_story
            paragraphs=read_story(data)
        else:
            paragraphs=_docx(data)
        if not paragraphs:return False
        candidate=obj.copy()
        # Embedded selections can be stretched relative to the Word page.
        # Scale consistently from the vertical extent when a single row of
        # large equations occupies the original preview rectangle.
        natural=sum(max([r.get("size",12)*(2.25 if r["kind"]=="math" else 1.2)
                         for r in p["runs"]]+[12])*p.get("line",1) for p in paragraphs)
        scale=1 if binary else max(.1,min(8,obj["h"]/natural))
        for p in paragraphs:
            p["tabSize"]=min(obj["w"],p.get("tabSize",36)*scale)
            for r in p["runs"]:
                if "size" in r:r["size"]=round(r["size"]*scale,3)
        if not apply_text(candidate,dict(version=1,native=True,fit=True,paragraphs=paragraphs,
                                         insets=[0,0,0,0],wrap=binary,
                                         vertical="top" if binary else "middle")):return False
        if candidate.get("asset"):
            candidate["original"]={k:candidate[k] for k in ("type","text","omml","color","font","size","bold","fill")
                                   if k in candidate}
        candidate["pptWord"]="doc" if binary else "docx"
        obj.update(candidate)
        return True
    except (ValueError,TypeError,KeyError,IndexError,ImportError,ET.ParseError,OSError,BadZipFile,
            NotImplementedError,UnicodeError,RecursionError,OverflowError,struct.error):
        return False
