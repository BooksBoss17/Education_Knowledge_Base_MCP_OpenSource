"""Structured text in classpage/1. Only this module writes the compatibility projections."""
from __future__ import annotations

import copy
import math
import re
from xml.etree import ElementTree as ET

from equations import (NS, check_display_text, check_omml, input_for_omml, is_omml,
                       office_math, run, tag)

M = "{"+NS+"}"
ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
CHAR_STYLE = {"font","latin","size","color","bold","italic","underline","shift","tracking"}
PARA_STYLE = {"align","line","linePt","before","after","indent","left","right"}
GUIDE = {
    "read":"富文本以 richText.paragraphs[].runs[] 为准，按 id 定位。text 和整框 omml 是兼容投影。先读取最新页和 revision。",
    "edit":"编辑路径 slides/页ID/elements/对象ID/richText/片段或段落ID。改字带 expected 旧值，start 是从 0 开始的 Unicode 字符位置，可省略并匹配整个片段。改公式带 leaf（按 m:t 文档顺序从 0 起）和旧值，或整个片段的 omml。段落和片段样式写 style。插入和分段可提交完整 richText，保留未改 ID 与 OMML。冲突后重读。",
    "examples":[
        {"path":["slides","p1","elements","label","richText","r2"],"value":{"start":0,"expected":"原","text":"新"}},
        {"path":["slides","p1","elements","label","richText","r4"],"value":{"leaf":0,"expected":"12","text":"142"}},
        {"path":["slides","p1","elements","label","richText","p1"],"value":{"style":{"align":"center","line":1.5}}},
    ],
}


def require(ok, message="富文本结构无效"):
    if not ok:
        raise ValueError(message)


def bounded(v, minimum, maximum):
    return type(v) in (int, float) and math.isfinite(v) and minimum <= v <= maximum


def _style(part):
    for name in ("font","latin"):
        if name in part:
            v = part[name]
            require(isinstance(v,str) and len(v)<=150 and not re.search(r'[\x00-\x1f;{}]',v),"文字字体无效")
    if "color" in part:
        require(isinstance(part["color"],str) and re.fullmatch(r"#[a-fA-F0-9]{6}",part["color"]),"文字颜色无效")
    for name in ("bold","italic","underline"):
        require(type(part.get(name,False)) is bool,"文字样式需要布尔值")
    require(bounded(part.get("size",24),.01,100000) and bounded(part.get("shift",0),-10,10)
            and bounded(part.get("tracking",0),-1000,1000),"字号、字距或基线偏移无效")


def items(doc):
    for p in doc["paragraphs"]:
        yield p
        yield from p["runs"]


def runs(doc):
    for p in doc["paragraphs"]:
        yield from p["runs"]


def math_root(xml):
    require(isinstance(xml,str) and len(xml)<=200000 and is_omml(xml),"请提供有效的 Office Math 公式")
    root=ET.fromstring(xml)
    stack=[(root,1)]
    while stack:
        n,d=stack.pop()
        require(d<90,"公式嵌套过深")
        stack.extend((c,d+1) for c in n)
    return root


def validate(doc):
    require(isinstance(doc,dict) and doc.get("version")==1 and type(doc.get("version")) is int,
            "无法识别富文本版本")
    paragraphs=doc.get("paragraphs")
    require(isinstance(paragraphs,list) and 0<len(paragraphs)<=5000,"段落列表无效")
    require(doc.get("vertical","top") in ("top","middle","bottom") and
            type(doc.get("wrap",True)) is bool,"文本框布局无效")
    insets=doc.get("insets",[0]*4)
    require(isinstance(insets,list) and len(insets)==4 and all(bounded(n,-10000,10000) for n in insets),
            "文本框内边距无效")
    if "grid" in doc:
        grid=doc["grid"]
        require(isinstance(grid,dict) and all(isinstance(grid.get(k),list) and grid[k] and
            all(bounded(v,.001,100000) for v in grid[k]) for k in ("rows","columns")),"公式表格尺寸无效")
        count=len(grid["rows"])*len(grid["columns"])
        require(isinstance(grid.get("cells"),list) and len(grid["cells"])==count<=5000,"公式表格网格无效")
        for c in grid["cells"]:
            require(isinstance(c,dict) and c.get("vertical","top") in ("top","middle","bottom"))
            require(all(isinstance(c[k],str) and re.fullmatch("#[a-fA-F0-9]{6}",c[k])
                        for k in ("border","fill") if k in c),"单元格颜色无效")
            if "insets" in c:
                require(isinstance(c["insets"],list) and len(c["insets"])==4 and all(
                    bounded(n,-10000,10000) for n in c["insets"]),"单元格边距无效")
        indices=[p.get("cell") for p in paragraphs if isinstance(p,dict)]
        require(all(type(n) is int for n in indices) and sorted(indices)==indices
                and set(indices)==set(range(count)),"请保留原有行列，每个单元格至少有一个段落")
    seen=set()
    def identify(node):
        require(isinstance(node,dict))
        ident=node.get("id")
        require(isinstance(ident,str) and ID.fullmatch(ident) and
                ident not in {"__proto__","prototype","constructor"} and ident not in seen,
                "段落和片段需要不重复的 ID")
        seen.add(ident)
        require(len(seen)<=30000,"富文本片段过多")
    length=0
    for p in paragraphs:
        identify(p)
        require(isinstance(p.get("runs"),list),"文字片段列表无效")
        require(p.get("align","left") in ("left","right","center","justify")
                and bounded(p.get("line",1.2),.1,20) and bounded(p.get("linePt",0),0,10000)
                and all(bounded(p.get(k,0),-10000,10000) for k in ("before","after","indent","left","right")),
                "段落对齐或间距无效")
        for r in p["runs"]:
            identify(r)
            _style(r)
            kind=r.get("kind")
            if kind=="text":
                value=r.get("text")
                require(isinstance(value,str) and not re.search(r"[\r\n\x00-\x08\x0b-\x1f\ud800-\udfff]",value),
                        "请把段落和换行分别放入段落列表和 break 片段")
                length+=len(value)
            elif kind=="math":
                math_root(r.get("omml"))
                length+=len(r["omml"])
            else:
                require(kind=="break","未知文字片段类型")
                length+=1
            require(length<=2_000_000,"富文本框内容过大")


def xml(node):
    return ET.tostring(node,encoding="unicode")


def linear(node):
    value=input_for_omml(node)
    if value.startswith("<") and node.tag in (M+"oMath",M+"oMathPara"):
        # Preserve the full XML on the run. Search and plain-text copy need readable text.
        return "".join(t.text or "" for t in node.iter(M+"t"))
    return value


def part_text(r):
    if r["kind"]=="math":
        return linear(math_root(r["omml"]))
    return r["text"] if r["kind"]=="text" else "\n"


def summary(doc,limit=8000):
    """Expose locations without duplicating inert Office XML in chat."""
    rows=[]
    result={"paragraphs":rows}
    for p in doc["paragraphs"]:
        row={k:p[k] for k in ("id","align","line","linePt","cell") if k in p}
        row["runs"]=[]
        rows.append(row)
        for r in p["runs"]:
            part={k:v for k,v in r.items() if k in CHAR_STYLE or k in ("id","kind","text")}
            if r["kind"]=="math":
                root=math_root(r["omml"])
                part["text"]=linear(root)
                part["leaves"]=[t.text or "" for t in root.iter(M+"t")]
            limit-=len(part.get("text",""))+len(part.get("leaves",[]))*4+30
            if limit<0:
                result["truncated"]=True
                return result
            row["runs"].append(part)
    return result


def projection(doc):
    """Office-compatible single expression for older readers. Never used to rebuild styled runs."""
    full,expr=[],tag("oMath")
    only=None
    def literal(value):
        full.append(value)
        node=run(value)
        node.insert(0,tag("rPr",tag("nor")))
        expr.append(node)
    for i,p in enumerate(doc["paragraphs"]):
        if i:
            literal("\n")
        for r in p["runs"]:
            if r["kind"]!="math":
                literal(part_text(r))
                continue
            only=r["omml"]
            root=math_root(only)
            full.append(linear(root))
            for equation in root.iter(M+"oMath"):
                expr.extend(equation)
    text="".join(full)
    require(len(text)<=200000,"文本框内容过长")
    if only and len(full)>1:
        only=xml(expr)
    return text,only


def edit_part(obj, before, ident, change, conflict):
    """An optimistic path to a single paragraph/run. No list indexes on the wire."""
    def locate(target):
        doc=target.get("richText") if isinstance(target,dict) else None
        if not doc:
            return None
        validate(doc)
        return next((n for n in items(doc) if n["id"]==ident),None)
    current,base=locate(obj),locate(before)
    if current is None or base is None or obj.get("type")!=before.get("type"):
        raise conflict("文字片段已不存在，请刷新后重试")
    if current!=base and ("runs" not in current or "runs" not in base or
            {k:v for k,v in current.items() if k!="runs"}!={k:v for k,v in base.items() if k!="runs"}):
        raise conflict("文字片段已被其他操作者修改，请刷新后重试")
    require(isinstance(change,dict) and change and set(change)<={"text","expected","start","leaf","slot","style","omml"},
            "请指定要修改的文字、公式或样式")
    kind=current.get("kind","paragraph")
    if "style" in change:
        style=change["style"]
        require(isinstance(style,dict) and style and set(style)<=(PARA_STYLE if kind=="paragraph" else CHAR_STYLE),
                "段落或片段样式无效")
        current.update(style)
        if "line" in style and "linePt" not in style:
            current.pop("linePt",None)
    expected=change.get("expected")
    if "omml" in change:
        require(kind=="math" and set(change)<={"omml","expected","style"},"请选择公式片段")
        if "expected" in change and expected!=current["omml"]:
            raise conflict("原公式不一致，请刷新后重试")
        current["omml"]=change["omml"]
    elif "text" in change:
        value=change["text"]
        require(isinstance(value,str) and isinstance(expected,str),"局部修改需要 text 与 expected 旧值")
        if kind=="text":
            require("leaf" not in change and "slot" not in change,"请对公式使用 leaf")
            start=change.get("start",0)
            old=current["text"]
            require(type(start) is int and 0<=start<=len(old),"文字位置越界")
            if (old[start:start+len(expected)] if "start" in change else old)!=expected:
                raise conflict("原文字不一致，请刷新后重试")
            current["text"]=old[:start]+value+old[start+len(expected):]
        elif kind=="math":
            require("start" not in change and (("leaf" in change) != ("slot" in change)),
                    "请指定一个公式文字节点 leaf 或唯一槽位 slot")
            root=math_root(current["omml"])
            if "slot" in change:
                slot=change["slot"]
                require(slot in ("num","den","sub","sup","deg","e"),"未知公式槽位")
                fields=list(root.iter(M+slot))
                require(len(fields)==1 and all(n.tag==M+"r" for n in fields[0]),
                        "槽位复杂或不唯一，请改用 leaf 指定 m:t 序号")
                nodes=list(fields[0].iter(M+"t"))
                require(nodes,"槽位无文字，请提交该片段的 omml")
            else:
                leaves=list(root.iter(M+"t"))
                i=change["leaf"]
                require(type(i) is int and 0<=i<len(leaves),"公式文字节点越界")
                nodes=[leaves[i]]
            if "".join(t.text or "" for t in nodes)!=expected:
                raise conflict("原公式文字不一致，请刷新后重试")
            if expected!=value:
                _write_slot(nodes,expected,value)
                current["omml"]=xml(root)
        else:
            require(False,"只能在文字或公式片段内改字")
    else:
        require(set(change)=={"style"},"未指定片段修改")
    if kind=="paragraph":
        base.update({k:v for k,v in current.items() if k!="runs"})
        if "linePt" not in current:
            base.pop("linePt",None)
    else:
        base.clear()
        base.update(copy.deepcopy(current))


def _difference(old,new):
    left=0
    while left<min(len(old),len(new)) and old[left]==new[left]:
        left+=1
    right=0
    while right<min(len(old),len(new))-left and old[-right-1]==new[-right-1]:
        right+=1
    return left,len(old)-right,new[left:len(new)-right]


def _write_slot(nodes,old,new):
    left,end,value=_difference(old,new)
    pos=0
    for n in nodes:
        stop=pos+len(n.text or "")
        replacement=""
        if left<stop or n is nodes[-1]:
            replacement,value=value,""
        n.text=old[pos:min(left,stop)]+replacement+old[max(end,pos):stop]
        pos=stop


def _replace_text(doc,old,new):
    """Bridge a legacy /text write only when it can be applied without losing math or styles."""
    if old==new:
        return
    left,end,value=_difference(old,new)
    pos=0
    for p in doc["paragraphs"]:
        for r in p["runs"]:
            text=part_text(r)
            if r["kind"]=="text" and pos<=left<=end<=pos+len(text) and not re.search(r"[\n\r]",value):
                r["text"]=text[:left-pos]+value+text[end-pos:]
                return
            pos+=len(text)
        pos+=1
    require(False,"这次替换跨越了文字样式或公式。请在画布双击局部修改，或按 richText 片段 ID 编辑。")


def follow_paragraphs(steps,key,old,new):
    """A split inherits its original reveal. A soft break doesn't create a new animation target."""
    before=[p["id"] for p in old["paragraphs"]]
    after=[p["id"] for p in new["paragraphs"]]
    if before==after:
        return
    previous={name:i for i,name in enumerate(before)}
    owner=next((previous[name] for name in after if name in previous),0)
    indices=[]
    for name in after:
        owner=previous.get(name,owner)
        indices.append(owner)
    for step in steps:
        if step.get("target")!=key:
            continue
        pair=step.get("pptParagraph")
        if not isinstance(pair,list) or len(pair)!=2 or not all(type(k) is int for k in pair):
            continue
        first,last=pair
        matches=[i for i,n in enumerate(indices) if first<=n<=last]
        if matches:
            step["pptParagraph"]=[matches[0],matches[-1]]
        else:
            # A removed paragraph no longer has a separate layer. Keep the existing timing
            # sequence and target the surviving merged paragraph, never the entire shape.
            nearest=min(range(len(after)),key=lambda i:abs(indices[i]-first))
            step["pptParagraph"]=[nearest,nearest]


def sync(obj,old,authored=False):
    """Apply explicit structured edits and safe legacy operations. Keep source-only openings inert."""
    doc=obj["richText"]
    validate(doc)
    before=old.get("richText")
    if old and before and doc==before:
        if obj.get("omml")!=old.get("omml") or obj["text"]!=old["text"]:
            all_runs=list(runs(doc))
            if len(all_runs)==1 and all_runs[0]["kind"]=="math":
                all_runs[0]["omml"]=(obj["omml"] if obj.get("omml")!=old.get("omml") and obj.get("omml")
                                     else office_math(obj["text"]))
            else:
                require(obj.get("omml")==old.get("omml"),"请按片段修改混排公式")
                _replace_text(doc,old["text"],obj["text"])
        for prop in ("color","font","size","bold","align"):
            if old.get(prop)==obj.get(prop):
                continue
            for item in doc["paragraphs"] if prop=="align" else runs(doc):
                item[prop]=obj[prop]
                if prop=="font":
                    item.pop("latin",None)
                if prop=="size":
                    item.pop("tracking",None)
    if before and doc==before:
        require(obj["type"]==old["type"],"请通过片段内容更改富文本对象类型")
        require(obj.get("richChanged")==old.get("richChanged"),"请勿直接修改富文本呈现状态")
        return
    if authored:
        known={r["id"]:r for r in runs(before)} if before else {}
        for r in runs(doc):
            prior=known.get(r["id"],{})
            if r["kind"]=="math" and r.get("omml")!=prior.get("omml"):
                check_omml(r["omml"])
            if r["kind"]=="text" and r["text"]!=prior.get("text"):
                check_display_text(r["text"])
    text,math_xml=projection(doc)
    if old and before and doc!=before and obj["text"] not in (old["text"],text):
        require(False,"不能同时提交不一致的富文本和整框文字")
    # An imported document may use a different linear spelling for the same expression.
    if not old and not authored and obj.get("original") and not obj.get("richChanged") and obj.get("omml"):
        return
    obj["text"]=text
    obj["type"]="formula" if math_xml else "text"
    if math_xml:
        obj["omml"]=math_xml
    else:
        obj.pop("omml",None)
    if old or authored:
        obj["richChanged"]=True
        # The original WPS bounds now describe obsolete glyphs. Live paragraphs are remeasured.
        for key in ("pptText","pptUnits","pptLines"):
            obj.pop(key,None)

