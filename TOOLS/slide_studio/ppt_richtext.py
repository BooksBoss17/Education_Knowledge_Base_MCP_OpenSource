"""Read DrawingML paragraphs and hydrate old, provenanced PPT imports without rewriting them."""
import colorsys
import hashlib
import os
import re
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from richtext import M, math_root, projection, validate, xml
from equations import tag

A="{http://schemas.openxmlformats.org/drawingml/2006/main}"
A14="{http://schemas.microsoft.com/office/drawing/2010/main}"
MC="{http://schemas.openxmlformats.org/markup-compatibility/2006}"
P="{http://schemas.openxmlformats.org/presentationml/2006/main}"
PT=12700


def active(root):
    """Walk one branch per AlternateContent. WPS often duplicates the shape ID in Fallback."""
    yield root
    if root.tag==MC+"AlternateContent":
        choices=root.findall(MC+"Choice")
        selected=next((c for c in choices if "a14" in c.get("Requires","").split()
                       or c.find(".//"+M+"oMath") is not None),None)
        if selected is None:
            selected=choices[0] if choices else root.find(MC+"Fallback")
        if selected is not None:
            yield from active(selected)
        return
    for child in root:
        yield from active(child)


def _num(node,attr,unit=1,default=0):
    try:
        return round(int(node.get(attr))/unit,5)
    except (TypeError,ValueError,OverflowError,AttributeError):
        return default


def slide_theme(archive,part,slide,cache):
    """Resolve each slide's own layout and master. Presentations need not share a theme."""
    from pptx_media import relations
    def linked(doc,folder):
        return next((name for name in relations(archive,doc).values() if name.startswith("ppt/"+folder+"/")
                     and name.endswith(".xml") and name in archive.NameToInfo),None)
    layout=linked(part,"slideLayouts")
    if not layout:
        return {}
    if layout not in cache:
        master=linked(layout,"slideMasters")
        theme=linked(master,"theme") if master else None
        values={}
        if theme:
            source=ET.fromstring(archive.read(theme))
            colors=source.find(".//"+A+"clrScheme")
            for slot in colors if colors is not None else ():
                if not len(slot):
                    continue
                color=slot[0].get("lastClr") or slot[0].get("val","")
                if re.fullmatch(r"[0-9a-fA-F]{6}",color):
                    values[slot.tag.rsplit("}",1)[-1]]=color.upper()
            for k,name in (("mj","majorFont"),("mn","minorFont")):
                group=source.find(".//"+A+name)
                if group is None:continue
                for kind in ("latin","ea","cs"):
                    font=group.find(A+kind)
                    face=font.get("typeface") if font is not None else None
                    if not face and kind=="ea":
                        face=next((n.get("typeface") for n in group.findall(A+"font") if n.get("script")=="Hans"),"")
                    if face:
                        values["+"+k+"-"+("lt" if kind=="latin" else kind)]=face
            for path,tagname in ((master,P+"clrMap"),(layout,A+"overrideClrMapping")):
                mapping=ET.fromstring(archive.read(path)).find(".//"+tagname)
                if mapping is not None:
                    values.update({k:values[v] for k,v in mapping.attrib.items() if v in values})
        cache[layout]=values
    theme=cache[layout]
    override=slide.find(".//"+A+"overrideClrMapping")
    if override is not None:
        return {**theme,**{k:theme[v] for k,v in override.attrib.items() if v in theme}}
    return theme


def _color(pr,theme):
    fill=pr.find(A+"solidFill")
    if fill is None or not len(fill):
        return
    node=fill[0]
    value=node.get("val","")
    if node.tag==A+"schemeClr":
        value=theme.get(value,"")
    if not re.fullmatch(r"[0-9a-fA-F]{6}",value):
        return
    rgb=[int(value[i:i+2],16)/255 for i in (0,2,4)]
    for op in node:
        k=op.tag.rsplit("}",1)[-1]
        amount=_num(op,"val",100000)
        if k in ("lumMod","lumOff"):
            h,l,s=colorsys.rgb_to_hls(*rgb)
            l=l*amount if k=="lumMod" else l+amount
            rgb=colorsys.hls_to_rgb(h,min(1,max(0,l)),s)
        elif k in ("tint","shade"):
            rgb=[n*amount+(1-amount if k=="tint" else 0) for n in rgb]
    return "#"+"".join(f"{round(min(1,max(0,n))*255):02X}" for n in rgb)


def _style(pr,theme=None):
    result={}
    theme=theme or {}
    if pr is None:
        return result
    size=_num(pr,"sz",100)
    if size>0:
        result["size"]=size
    for attr,prop in (("b","bold"),("i","italic"),("u","underline")):
        if attr in pr.attrib:
            result[prop]=pr.get(attr) not in ("none","0","false","off")
    for attr,prop,unit in (("baseline","shift",100000),("spc","tracking",100)):
        if attr in pr.attrib:
            result[prop]=_num(pr,attr,unit)
    for face,prop in (("latin","latin"),("ea","font")):
        font=pr.find(A+face)
        name=font.get("typeface","") if font is not None else ""
        name=theme.get(name,name) if name.startswith("+") else name
        if name and not name.startswith("+") and len(name)<=150:
            result[prop]=name
    color=_color(pr,theme)
    if color:
        result["color"]=color
    return result


def _paragraph(pr,default_size):
    result={}
    if pr is None:
        return result
    align={"ctr":"center","l":"left","r":"right","just":"justify","dist":"justify"}.get(pr.get("algn"))
    if align:
        result["align"]=align
    for attr,prop in (("indent","indent"),("marL","left"),("marR","right")):
        if attr in pr.attrib:
            result[prop]=_num(pr,attr,PT)
    for name,key in (("lnSpc","line"),("spcBef","before"),("spcAft","after")):
        pct=_num(pr.find(A+name+"/"+A+"spcPct"),"val",100000)
        pt=_num(pr.find(A+name+"/"+A+"spcPts"),"val",100)
        if pct>0:
            result[key]=pct if key=="line" else round(pct*default_size,3)
        elif pt>0:
            result["linePt" if key=="line" else key]=pt
    return result


def _extract(body,obj,theme=None):
    doc={"version":1,"paragraphs":[]}
    bp=body.find(A+"bodyPr")
    ink=bool(obj.get("original") and obj.get("asset"))
    if ink:
        doc["ink"]=True
    if bp is not None:
        # Raster layers are already cropped to ink by WPS, so adding shape insets twice clips text.
        if not ink:
            doc["insets"]=[_num(bp,k,PT,v) for k,v in (("lIns",7.2),("tIns",3.6),("rIns",7.2),("bIns",3.6))]
            doc["vertical"]={"ctr":"middle","b":"bottom"}.get(bp.get("anchor"),"top")
        doc["wrap"]=bp.get("wrap")!="none"
    # Raw properties stay inert. Recognized text and math are only stored once in the run model.
    # This preserves language, tabs, custom attributes and extension nodes on round trip.
    body_nodes=[xml(c) for c in body if c.tag!=A+"p"]
    if body_nodes:
        doc["office"]=body_nodes
    index=0
    for n,para in enumerate(body.findall(A+"p"),1):
        pr=para.find(A+"pPr")
        level=max(0,min(8,_num(pr,"lvl")))
        base=body.find(A+"lstStyle/"+A+f"lvl{int(level)+1}pPr")
        default={}
        p={"id":"p"+str(n),"runs":[]}
        for props in (base,pr):
            if props is not None:
                default.update(_style(props.find(A+"defRPr"),theme))
                p.update(_paragraph(props,default.get("size",obj["size"])))
        for child in para:
            kind=child.tag
            if kind in (A+"r",A+"br",A+"fld"):
                style=child.find(A+"rPr")
                value=child.findtext(A+"t",default="")
                part={**default,**_style(style,theme)}
                if kind==A+"br":
                    part["kind"]="break"
                else:
                    part.update(kind="text",text=value)
                if style is not None:
                    part["office"]=xml(style)
                if kind==A+"fld":
                    part["field"]=dict(child.attrib)
            elif kind==A14+"m" or kind in (M+"oMath",M+"oMathPara"):
                seq=[child] if kind!=A14+"m" else [c for c in child if c.tag in (M+"oMath",M+"oMathPara")]
                for node in seq:
                    if node.find(".//"+M+"t") is None:
                        continue
                    # Do not explode a fraction into the several overlapping ranges reported by WPS.
                    style=_style(node.find(".//"+A+"rPr"),theme)
                    index+=1
                    p["runs"].append({**default,**style,"kind":"math","id":"r"+str(index),"omml":xml(node)})
                continue
            else:
                p.setdefault("office",[]).append(xml(child))
                continue
            index+=1
            part["id"]="r"+str(index)
            p["runs"].append(part)
        doc["paragraphs"].append(p)
    measures=obj.get("pptUnits",{}).get("paragraph",[])
    if ink:
        for p in doc["paragraphs"]:
            p["inkLine"]=p.get("linePt") or p.get("line",1)
    if ink and len(measures)==len(doc["paragraphs"]):
        for p,rect in zip(doc["paragraphs"],measures):
            if not isinstance(rect,list) or len(rect)!=4 or not all(type(n) in (int,float) for n in rect):
                continue
            if len(rect)==4 and 0<rect[0]<.1:
                p["left"]=round(rect[0]*obj["w"],3)
            em=max((r.get("size",obj["size"]) for r in p["runs"]),default=obj["size"])
            advance=p.get("linePt") or em*1.2*p.get("line",1)
            if rect[3]*obj["h"]>1.8*advance:
                p["inkAdvance"]=round(advance,4)
    return doc


def _table(table,obj,theme=None):
    """Keep true cells separate. Unknown spans stay on the original surface instead of flattening."""
    cols=[_num(c,"w",PT) for c in table.findall(A+"tblGrid/"+A+"gridCol")]
    rows=table.findall(A+"tr")
    grid={"columns":cols,"rows":[_num(tr,"h",PT) for tr in rows],"cells":[]}
    doc={"version":1,"paragraphs":[],"grid":grid}
    n=0
    for row in rows:
        cells=row.findall(A+"tc")
        if len(cells)!=len(cols):
            raise ValueError("表格列数不一致")
        for cell in cells:
            body=cell.find(A+"txBody")
            if body is None or any(cell.get(k) not in (None,"0","false") for k in ("hMerge","vMerge")) or any(
                    cell.get(k,"1")!="1" for k in ("gridSpan","rowSpan")):
                raise ValueError("保留合并表格的原外观")
            pr=cell.find(A+"tcPr")
            info={}
            if pr is not None:
                info["office"]=xml(pr)
                info["insets"]=[_num(pr,k,PT,v) for k,v in (("marL",3.6),("marT",0),("marR",3.6),("marB",0))]
                info["vertical"]={"ctr":"middle","b":"bottom"}.get(pr.get("anchor"),"top")
                for value,path in (("fill","solidFill"),("border","lnT/"+A+"solidFill")):
                    color=pr.find(A+path+"/"+A+"srgbClr")
                    if color is not None and re.fullmatch("[0-9a-fA-F]{6}",color.get("val","")):
                        info[value]="#"+color.get("val")
            for p in _extract(body,obj,theme)["paragraphs"]:
                p["id"]="p"+str(len(doc["paragraphs"])+1)
                p["cell"]=len(grid["cells"])
                for r in p["runs"]:
                    n+=1
                    r["id"]=f"r{n}"
                doc["paragraphs"].append(p)
            grid["cells"].append(info)
    return doc


def attach_body(obj,shape,*,legacy=False,theme=None):
    body=shape.find(P+"txBody")
    table=shape.find(".//"+A+"tbl") if shape.tag==P+"graphicFrame" else None
    if (body is None and table is None) or obj.get("type") not in ("text","formula","table","image"):
        return False
    if legacy and obj.get("original") and any(obj.get(k)!=v for k,v in obj["original"].items()):
        return False
    try:
        doc=_table(table,obj,theme) if table is not None else _extract(body,obj,theme)
        validate(doc)
        text,expr=projection(doc)
        if expr:
            original=obj.get("omml")
            if legacy:
                # Compare parsed content, not namespace prefixes. Never borrow information for a
                # different object even if its ID survived an earlier copy or page reorder.
                actual=math_root(original)
                expected=math_root(expr)
                if expected.tag==M+"oMathPara" and len(expected.findall(M+"oMath"))==1:
                    expected=expected.find(M+"oMath")
                if xml(actual)!=xml(expected):
                    return False
            else:
                obj.update(type="formula",text=text,omml=expr)
        elif not text or text!=obj.get("text") or obj.get("type")!="text":
            return False
    except (ValueError,OverflowError,RecursionError,ET.ParseError):
        return False
    obj["richText"]=doc
    return True


def _legacy_math(obj):
    """Best-effort recovery from the literal separators emitted by the old mixed-box importer."""
    if not obj.get("original") or obj.get("original",{}).get("omml")!=obj.get("omml"):
        return
    root=math_root(obj.get("omml"))
    def literal(c):
        return c.tag==M+"r" and len(c)==2 and c.find(M+"rPr/"+M+"nor") is not None and c.find(M+"t") is not None
    if not any(literal(c) for c in root) or not any(not literal(c) for c in root):
        return
    style=_style(root.find(".//"+A+"rPr"))
    common={k:v for k,v in style.items() if k in ("size","color")}
    ps=[{"id":"p1","runs":[]}]
    expr=tag("oMath")
    i=0
    def append(**values):
        nonlocal i
        i+=1
        ps[-1]["runs"].append({"id":f"r{i}",**common,**values})
    for item in [*root,None]:
        if item is not None and not literal(item):
            expr.append(item)
            continue
        if len(expr):
            append(kind="math",omml=xml(expr))
            expr=tag("oMath")
        if item is not None:
            value=item.findtext(M+"t",default="")
            if value=="\n":
                ps.append({"id":"p"+str(len(ps)+1),"runs":[]})
            else:
                append(kind="text",text=value)
    doc={"version":1,"paragraphs":ps,"recovered":True,"ink":True}
    validate(doc)
    if projection(doc)[0]==obj["text"]:
        obj["richText"]=doc


def _legacy_lines(obj):
    """Older native SVG text boxes stored run offsets in UTF-16 units."""
    layout=obj["pptText"]
    pieces=obj["text"].split("\n")
    if layout.get("lengths")!=[len(v.encode("utf-16-le"))//2 for v in pieces]:
        return
    raw=obj["text"].encode("utf-16-le")
    pp=[{"id":f"p{i+1}","runs":[]} for i in range(len(pieces))]
    seq=0
    for line in layout["lines"]:
        p=pp[line["paragraph"]]
        for source in line["runs"]:
            seq+=1
            text=raw[2*source["start"]:2*source["end"]].decode("utf-16-le")
            part={k:source[k] for k in ("size","font","color","bold","italic","underline","shift") if k in source}
            for k in ("font","color","bold","size"):
                if layout["original"].get(k)!=obj.get(k):
                    part[k]=obj[k]
            p["runs"].append(dict(part,id=f"r{seq}",kind="text",text=text))
    doc={"version":1,"paragraphs":pp,"recovered":True}
    validate(doc)
    if projection(doc)[0]==obj["text"]:
        obj["richText"]=doc


def recover(obj):
    if "richText" in obj:
        return
    try:
        if obj.get("type")=="formula" and obj.get("omml") and not obj.get("pptTableLocked"):
            _legacy_math(obj)
        elif obj.get("type")=="text" and obj.get("pptText"):
            _legacy_lines(obj)
    except (ET.ParseError,ValueError,KeyError,TypeError,IndexError,AttributeError,RecursionError):
        return  # An optional historical measurement must never prevent opening.


@lru_cache(maxsize=4)
def _source_shapes(path,stamp,size,fingerprints):
    from portable import source_fingerprint
    from pptx_media import relations,REL
    # Only the local history of this application can nominate a source. No document-supplied path.
    result={}
    with Path(path).open("rb") as stream:
        digest=hashlib.file_digest(stream,"sha256").hexdigest()
        if source_fingerprint(Path(path).name,[digest]) not in fingerprints:
            return result
        stream.seek(0)
        with ZipFile(stream) as archive:
            doc="ppt/presentation.xml"
            links=relations(archive,doc)
            content=ET.fromstring(archive.read(doc))
            themes={}
            limit=24*1024*1024
            for i,ref in enumerate(content.findall("./{*}sldIdLst/{*}sldId"),1):
                part=links[ref.get("{"+REL+"}id")]
                limit-=archive.getinfo(part).file_size
                if limit<0:
                    break
                slide=ET.fromstring(archive.read(part))
                shapes=slide.find("./{*}cSld/{*}spTree")
                if shapes is None:
                    continue
                theme=slide_theme(archive,part,slide,themes)
                for sh in active(shapes):
                    if sh.tag not in (P+"sp",P+"graphicFrame"):
                        continue
                    meta=sh.find("./*/{*}cNvPr")
                    if meta is not None and (sh.find(P+"txBody") is not None or sh.find(".//"+A+"tbl") is not None):
                        result[(f"p{i}",f"s{i}-"+meta.get("id",""))]=(sh,theme)
    return result


def hydrate(db,key,deck):
    """Only enrich in memory. No new version, disk save, WPS launch or changes to the linked PPTX."""
    if not any("richText" not in o and o.get("type") in ("text","formula") and
               (o.get("original") or o.get("pptText")) for p in deck["slides"].values() for o in p["elements"].values()):
        return
    row=db.execute("SELECT path FROM source_locations WHERE deck=?",(key,)).fetchone()
    if not row or not row[0].lower().endswith(".pptx") or row[0].startswith(("//","\\\\")):
        return
    try:
        stat=os.stat(row[0])
        if stat.st_size>512*1024*1024 or getattr(stat,"st_file_attributes",0)&0x1000:
            return
        hashes=tuple(v[0] for v in db.execute("SELECT fingerprint FROM opened_sources WHERE deck=?",(key,)))
        if not hashes:
            return
        found=_source_shapes(row[0],stat.st_mtime_ns,stat.st_size,hashes)
        for pid,page in deck["slides"].items():
            for oid,obj in page["elements"].items():
                shape=found.get((pid,oid))
                if shape is not None and "richText" not in obj:
                    attach_body(obj,shape[0],legacy=True,theme=shape[1])
    except (OSError,ET.ParseError,KeyError,ValueError,BadZipFile,RuntimeError):
        return

