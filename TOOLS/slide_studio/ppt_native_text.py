"""Read editable text, inline math, fields and table cells without using a rendered image."""
from __future__ import annotations

import math
import re
from collections import Counter
from xml.etree import ElementTree as ET

from richtext import projection, validate, xml
from ppt_richtext import _style, _paragraph, A, P, A14, M
from ppt_native_draw import num, fixed, EMU, color, paint, get_fill, tag, yes

ALIGN={"l":"left","r":"right","ctr":"center","just":"justify","dist":"justify","justLow":"justify"}
VERT={"t":"top","ctr":"middle","b":"bottom"}
CLEAN=re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def safe_font(name, default="宋体"):
    return re.sub(r'[\x00-\x1f;{}]',"",str(name or ""))[:150].strip() or default


def normalize(doc):
    for i,p in enumerate(doc["paragraphs"],1):
        p["id"]="p"+str(i)
        runs=[]
        for run in p["runs"]:
            if run.get("kind")!="text" or not re.search(r"[\r\n]",run["text"]):
                runs.append(run)
                continue
            for n,value in enumerate(re.split(r"\r\n?|\n",run["text"])):
                if n:runs.append({"kind":"break"})
                if value:runs.append({**run,"text":value})
        p["runs"]=runs
        for j,r in enumerate(runs,1):
            r["id"]=f"r{i}_{j}"
            for field in ("latin","font"):
                if field in r:r[field]=safe_font(r[field])
            if r.get("kind")=="text" and any(0xF000<=ord(ch)<0xF100 for ch in r["text"]):
                sym=r.get("symbol",r.get("latin",""))
                if sym.casefold()=="symbol":
                    from ppt_equation_recovery import SYMBOL
                    r["text"]="".join(SYMBOL.get(chr(ord(ch)-0xF000),ch)
                                       if 0xF000<=ord(ch)<0xF100 else ch for ch in r["text"])
                elif sym.casefold().startswith(("wingdings","webdings")):r["font"]=sym
            if "size" in r:r["size"]=fixed(num(r["size"],18,.01,10000))
            if "shift" in r:r["shift"]=fixed(num(r["shift"],0,-10,10))
            if "tracking" in r:r["tracking"]=fixed(num(r["tracking"],0,-1000,1000))
        for field in ("left","right","indent","before","after"):
            if field in p:p[field]=fixed(num(p[field],0,-10000,10000))
        if "line" in p:p["line"]=fixed(num(p["line"],1.2,.1,20))
    return doc


def apply_text(obj,doc):
    normalize(doc)
    validate(doc)
    text,formula=projection(doc)
    if not text.strip() and not formula and not doc.get("grid"):
        return False
    obj["richText"]=doc
    obj["text"]=text
    obj["type"]="formula" if formula else "text"
    if formula:obj["omml"]=formula
    runs=[r for p in doc["paragraphs"] for r in p["runs"] if r["kind"]!="break"]
    for name in ("font","size","color","bold"):
        count=Counter()
        for run in runs:
            if name in run:count[run[name]]+=max(1,len(run.get("text","")))
        if count:obj[name]=count.most_common(1)[0][0]
    first=doc["paragraphs"][0]
    obj["align"]=first.get("align","left") if first.get("align") in {"left","right","center"} else "left"
    return True


def _styled(pr,theme):
    if pr is None:return {}
    style=_style(pr,theme)
    fill=pr.find(A+"solidFill")
    if fill is not None and len(fill):
        style["color"]=color(fill[0],theme)[0]
    symbol=pr.find(A+"sym")
    if symbol is not None and symbol.get("typeface"):style["symbol"]=safe_font(symbol.get("typeface"))
    if pr.get("strike") in ("sngStrike","dblStrike"):style["strike"]=True
    if pr.get("cap")=="all":style["caps"]=True
    outline=pr.find("./{*}ln/{*}solidFill")
    if outline is not None and len(outline):
        sw=num(pr.find(A+"ln").get("w"),0,0,127000)/EMU
        if sw:style["outline"]=[fixed(sw),color(outline[0],theme)[0]]
    shadow=pr.find("./{*}effectLst/{*}outerShdw")
    if shadow is not None and len(shadow):
        angle=math.radians(num(shadow.get("dir"))/60000)
        dist=num(shadow.get("dist"),0,0,2540000)/EMU
        ink,opacity=color(shadow[0],theme)
        style["textShadow"]=[fixed(dist*math.cos(angle)),fixed(dist*math.sin(angle)),
                             fixed(num(shadow.get("blurRad"),0,0,2540000)/EMU),ink,opacity]
    return style


def _paragraph_defaults(sources, theme, fallback, level):
    para={}
    style=dict(fallback)
    for source in sources:
        if source is None:continue
        if tag(source) in ("pPr","defPPr") or tag(source).endswith("pPr"):
            nodes=[source]
        else:
            nodes=[source.find(A+"defPPr"),source.find(A+f"lvl{level+1}pPr")]
        for pr in nodes:
            if pr is None:continue
            style.update(_styled(pr.find(A+"defRPr"),theme))
            props=_paragraph(pr,style["size"])
            if "line" in props:para.pop("linePt",None)
            if "linePt" in props:para.pop("line",None)
            for src,dest in (("spcBef","before"),("spcAft","after")):
                if pr.find(A+src) is not None:para[dest]=0
            para.update(props)
            if pr.get("defTabSz"):
                para["tabSize"]=fixed(num(pr.get("defTabSz"),914400,12700,12700000)/EMU)
            positions=[num(n.get("pos")) for n in pr.findall("./{*}tabLst/{*}tab") if num(n.get("pos"))>0]
            if positions:
                para["tabSize"]=fixed(positions[0]/EMU)
            for node in pr:
                k=tag(node)
                if k=="buNone":
                    para.pop("bullet",None)
                    para.pop("numbering",None)
                if k=="buFont" and node.get("typeface"):
                    para["bulletFont"]=safe_font(node.get("typeface"))
                if k=="buSzPct":para["bulletScale"]=fixed(num(node.get("val"),100000,25000,400000)/100000)
                if k=="buSzTx":para.pop("bulletScale",None)
                if k=="buChar":
                    val=node.get("char","•")
                    para["bullet"]={"·":"•","\uf0b7":"•","\uf0a7":"▪","\uf0d8":"➢","\uf06c":"●"}.get(val,val)[:12]
                if k=="buAutoNum":
                    para["numbering"]=node.get("type","arabicPeriod")
                    para["start"]=int(num(node.get("startAt"),1,1,32767))
                if k=="buClr" and len(node):para["bulletColor"]=color(node[0],theme)[0]
    if "bullet" not in para and "numbering" not in para and para.get("indent",0)<0:
        # A disabled master bullet must not leave a hanging indent outside its frame.
        if abs(para["indent"]+para.get("left",0))<.01:
            para.pop("left",None);para.pop("indent",None)
    return para,style


def text_body(body, theme, *, fallback=None, inherit=(), anchors=(), page_num=1, scale=1):
    default={"size":18,"color":theme.get("tx1","000000"),"font":theme.get("+mn-ea","宋体"),
             "latin":theme.get("+mn-lt","Calibri"),**(fallback or {})}
    if not default["color"].startswith("#"):
        default["color"]="#"+default["color"]
    props={}
    shrink=1
    reduction=0
    for node in (*anchors,body.find(A+"bodyPr")):
        if node is None:continue
        props.update(node.attrib)
        norm=node.find(A+"normAutofit")
        if norm is not None:
            shrink=num(norm.get("fontScale"),100000,1000,100000)/100000
            reduction=num(norm.get("lnSpcReduction"),0,0,100000)/100000
        elif node.find(A+"noAutofit") is not None or node.find(A+"spAutoFit") is not None:
            shrink,reduction=1,0
    insets=[fixed(num(props.get(k),v*EMU,-1e8,1e8)/EMU*scale)
            for k,v in zip(("lIns","tIns","rIns","bIns"),(7.2,3.6,7.2,3.6))]
    doc={"version":1,"paragraphs":[],"insets":insets,
         "vertical":VERT.get(props.get("anchor"),"top"),"wrap":props.get("wrap")!="none",
         "native":True,"fit":shrink!=1}
    if props.get("vert") in ("eaVert","vert","vert270","wordArtVert","wordArtVertRtl","mongolianVert"):doc["writing"]=props["vert"]
    if num(props.get("numCol"),1)>1:
        doc.update(columns=int(num(props.get("numCol"),1,1,16)),gap=fixed(num(props.get("spcCol"))/EMU))
    counters={}
    for p in body.findall(A+"p"):
        pp=p.find(A+"pPr")
        level=int(num(pp.get("lvl"),0,0,8)) if pp is not None else 0
        sources=[*inherit,body.find(A+"lstStyle"),pp]
        para,base=_paragraph_defaults(sources,theme,default,level)
        if "numbering" in para:
            kind=para.pop("numbering")
            n=counters.get(level,para.pop("start",1))
            counters[level]=n+1
            label=chr((n-1)%26+ord("a")) if kind.startswith("alpha") else str(n)
            if "Uc" in kind:label=label.upper()
            para["bullet"]=("("+label+")" if "ParenBoth" in kind else label+")" if "Paren" in kind else label+".")
        para["runs"]=[]
        for child in p:
            kind=tag(child)
            if kind in ("r","br","fld"):
                pr=child.find(A+"rPr")
                r={**base,**_styled(pr,theme)}
                if kind=="br":
                    r["kind"]="break"
                else:
                    value=child.findtext(A+"t",default="")
                    if kind=="fld":
                        r["field"]=dict(child.attrib)
                        if child.get("type")=="slidenum":value=str(page_num)
                    r.update(kind="text",text=CLEAN.sub("",value))
                if pr is not None:
                    r["office"]=xml(pr)
                    link=pr.find(A+"hlinkClick")
                    if link is not None and pr.find(A+"solidFill") is None:
                        r.update(underline=True,color="#"+theme.get("hlink","0563C1"))
                para["runs"].append(r)
            elif child.tag in (A14+"m",M+"oMath",M+"oMathPara"):
                roots=[child] if kind!="m" else [t for t in child if t.tag in (M+"oMath",M+"oMathPara")]
                for node in roots:
                    if node.find(".//"+M+"t") is None:continue
                    r={**base,**_styled(node.find(".//"+A+"rPr"),theme)}
                    r.update(kind="math",omml=xml(node))
                    para["runs"].append(r)
        if para["runs"] and para["runs"][-1]["kind"]=="break":
            end_style=_styled(p.find(A+"endParaRPr"),theme)
            if "size" in end_style:
                para["breakEndSize"]=fixed(num(end_style["size"]*scale*shrink,18,.01,10000))
        if not para["runs"]:
            empty={**base,**_styled(p.find(A+"endParaRPr"),theme)}
            para["runs"].append(dict(empty,kind="text",text=""))
        for r in para["runs"]:
            r["size"]=fixed(r.get("size",18)*scale*shrink)
        if reduction and not para.get("linePt"):
            para["line"]=max(.1,para.get("line",1)-reduction)
        for k in ("left","right","indent","linePt","before","after"):
            if k in para:para[k]=fixed(para[k]*scale)
        doc["paragraphs"].append(para)
    if not doc["paragraphs"]:
        doc["paragraphs"]=[dict(runs=[])]
    return doc


def _table_sizes(nodes, key, extent):
    # Zero in an Office table denotes an automatic track in some exports.
    # Keeping the minimum nonzero value alone hides all of its content.
    values=[max(0,fixed(num(item.get(key))/EMU)) for item in nodes]
    missing=values.count(0)
    if missing:
        remaining=extent-sum(values)
        share=remaining/missing if remaining>0 else sum(values)/max(1,len(values)-missing)
        return [max(.01,fixed(v or share)) for v in values]
    return values


def table_body(table,theme,*,page_num=1,scale=1,width=0,height=0):
    columns=_table_sizes(table.findall("./{*}tblGrid/{*}gridCol"),"w",width)
    rows=table.findall("{*}tr")
    if not rows or not columns or len(rows)*len(columns)>5000:
        raise ValueError("无法读取表格行列")
    grid=dict(columns=columns,rows=_table_sizes(rows,"h",height),cells=[])
    doc=dict(version=1,paragraphs=[],grid=grid,native=True)
    props=table.find("{*}tblPr")
    styled=props is not None and bool(props.findtext(A+"tableStyleId"))
    banded=styled and yes(props.get("bandRow"))
    header=styled and yes(props.get("firstRow"))
    frames=set()
    for y,row in enumerate(rows):
        cells=row.findall("{*}tc")
        for x in range(len(columns)):
            cell=cells[x] if x<len(cells) else ET.Element(A+"tc")
            pr=cell.find(A+"tcPr")
            if pr is None:pr=ET.Element(A+"tcPr")
            bg=paint(get_fill(pr),theme).get("color")
            line=pr.find(A+"lnT")
            stroke=paint(get_fill(line),theme).get("color")
            entry=dict(vertical=VERT.get(pr.get("anchor"),"middle"),
                       insets=[fixed(num(pr.get(k),v*EMU,-1e8,1e8)/EMU*scale) for k,v in
                               zip(("marL","marT","marR","marB"),(7.2,3.6,7.2,3.6))])
            if bg:entry["fill"]=bg
            elif get_fill(pr) is None and header and not y:
                entry["fill"]="#"+theme.get("accent1","4472C4")
            elif get_fill(pr) is None and banded:
                entry["fill"]="#D9E3F2" if y%2 else "#EBF0F8"
            entry["border"]=stroke or ("#FFFFFF" if banded else "#808080")
            if (x,y) in frames:
                entry["merged"]=True
            else:
                cw=int(num(cell.get("gridSpan"),1,1,len(columns)-x))
                rh=int(num(cell.get("rowSpan"),1,1,len(rows)-y))
                if cw>1 or rh>1:
                    entry.update(colSpan=cw,rowSpan=rh)
                    frames.update((a,b)for a in range(x,x+cw)for b in range(y,y+rh))
            body=cell.find(A+"txBody")
            if body is None:body=ET.Element(A+"txBody")
            fallback={"color":"#FFFFFF","bold":True} if (header and not y and not bg) else {}
            for p in text_body(body,theme,scale=scale,page_num=page_num,fallback=fallback)["paragraphs"]:
                p["cell"]=len(grid["cells"])
                doc["paragraphs"].append(p)
            grid["cells"].append(entry)
    return doc
