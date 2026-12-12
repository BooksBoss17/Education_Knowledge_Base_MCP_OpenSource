"""Resolve embedded, browser-playable media using presentation order and OOXML relationships."""

import posixpath
import subprocess
import sys
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from equations import NS as MATH, input_for_omml
from pptx_motion import attach_motion
from ppt_timing import restore
from ppt_richtext import active, attach_body, slide_theme

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MIME = {
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
}


def relations(archive, part):
    parent, name = posixpath.split(part)
    try:
        xml = archive.read(posixpath.join(parent, "_rels", name + ".rels"))
    except KeyError:
        return {}
    out = {}
    for rel in ET.fromstring(xml):
        if rel.get("TargetMode") == "External":
            continue
        value = rel.get("Target", "")
        path = posixpath.normpath(
            value.lstrip("/")
            if value.startswith("/")
            else posixpath.join(parent, value)
        )
        if not path.startswith("../") and ":" not in path:
            out[rel.get("Id")] = path
    return out


def groups_for_export(source):
    """Expand only groups whose members need their own visual and timing identity."""
    plan={}
    with ZipFile(source) as archive:
        doc="ppt/presentation.xml"
        refs=relations(archive,doc)
        for n,ref in enumerate(ET.fromstring(archive.read(doc)).findall("./{*}sldIdLst/{*}sldId"),1):
            xml=ET.fromstring(archive.read(refs[ref.get("{"+REL+"}id")]))
            targets={t.get("spid") for t in xml.findall(".//{*}timing//{*}spTgt")}
            groups=[]
            for group in xml.findall("./{*}cSld/{*}spTree/{*}grpSp"):
                meta=group.find("./{*}nvGrpSpPr/{*}cNvPr")
                if meta is None: continue
                members={m.get("id") for m in group.findall(".//{*}cNvPr")}-{meta.get("id")}
                if members & targets or any(t.tag.rsplit("}",1)[-1] in {"oMath","oleObj","videoFile","audioFile"} for t in group.iter()):
                    groups.append(meta.get("id"))
            units={}
            for node in xml.findall(".//{*}timing//{*}cTn"):
                iterate=node.find("{*}iterate")
                unit={"lt":"char","wd":"word"}.get(iterate.get("type")) if iterate is not None else None
                if unit:
                    for target in node.findall("./{*}childTnLst//{*}spTgt"):
                        selected=units.setdefault(target.get("spid"),[])
                        if unit not in selected:selected.append(unit)
            # WPS TextRange alone cannot tell plain runs from embedded math,
            # dynamic fields, text art or automatically generated bullets.
            text_shapes=[]
            for shape in xml.findall("./{*}cSld/{*}spTree/{*}sp"):
                meta=shape.find("./{*}nvSpPr/{*}cNvPr")
                body=shape.find("./{*}txBody")
                if meta is None or body is None:
                    continue
                if any(t.tag.rsplit("}",1)[-1] in {
                        "fld","oMath","oMathPara","buChar","buAutoNum","buBlip","prstTxWarp","sp3d","scene3d"
                        } for t in body.iter()):
                    continue
                text_shapes.append(meta.get("id"))
            plan[str(n)]={"groups":groups,"units":units,"textShapes":text_shapes}
    return plan


def attach(store, deck, source, *, progress=None):
    warnings = set()
    converted={}
    themes={}
    with ZipFile(source) as z:
        doc = "ppt/presentation.xml"
        links = relations(z, doc)
        root = ET.fromstring(z.read(doc))
        for i, page_ref in enumerate(root.findall("./{*}sldIdLst/{*}sldId")):
            if i >= len(deck["order"]):
                break
            if progress:
                total=len(deck["order"])
                progress(94+4*i//total,f"处理公式和媒体 · 第 {i+1} / {total} 页")
            part = links[page_ref.get("{" + REL + "}id")]
            local = relations(z, part)
            slide = deck["slides"][deck["order"][i]]
            slide_xml = ET.fromstring(z.read(part))
            theme=slide_theme(z,part,slide_xml,themes)
            shapes = slide_xml.find(".//{*}spTree")
            if shapes is None:
                continue
            for shape in active(shapes):
                if shape.tag.rsplit("}",1)[-1] not in {"sp","pic","graphicFrame","cxnSp"}:
                    continue
                meta = shape.find("./*/{*}cNvPr")
                if meta is None:
                    continue
                target = slide["elements"].get(f"s{i + 1}-" + meta.get("id", ""))
                equations = shape.findall(f".//{{{MATH}}}oMath")
                structured=target and attach_body(target,shape,theme=theme)
                # A text box may mix prose and math. Keep its WPS appearance in that case.
                if (target and not structured and len(equations) == 1 and shape.tag.endswith("}sp") and
                        not any((t.text or "").strip() for t in shape.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/main}r/{http://schemas.openxmlformats.org/drawingml/2006/main}t"))):
                    target.update(type="formula", text=input_for_omml(equations[0]),
                                  omml=ET.tostring(equations[0], encoding="unicode"))
                    if "original" in target:
                        target["original"].update(type="formula", text=target["text"])
                elif equations and target and not structured:
                    # Keep rich paragraphs in document order. Never infer math from a picture.
                    drawing="{http://schemas.openxmlformats.org/drawingml/2006/main}"
                    math=f"{{{MATH}}}"
                    composite=ET.Element(math+"oMath")
                    def literal(value):
                        run=ET.SubElement(composite,math+"r")
                        ET.SubElement(ET.SubElement(run,math+"rPr"),math+"nor")
                        ET.SubElement(run,math+"t").text=value
                    def visit(node):
                        if node.tag==math+"oMath":
                            composite.extend(list(node))
                        elif node.tag==drawing+"t":
                            literal(node.text or "")
                        elif node.tag==drawing+"br":
                            literal("\n")
                        else:
                            for child in node: visit(child)
                    paragraphs=shape.findall(".//"+drawing+"p")
                    for idx,paragraph in enumerate(paragraphs):
                        if idx: literal("\n")
                        visit(paragraph)
                    if list(composite):
                        target.update(type="formula",text=input_for_omml(composite),omml=ET.tostring(composite,encoding="unicode"))
                        if "original" in target:
                            target["original"].update(type="formula",text=target["text"])
                ole=next((obj for obj in shape.findall(".//{*}oleObj") if any(
                    word in obj.get("progId","").lower() for word in ("equation","mathtype"))),None)
                if ole is not None and not equations:
                    file=local.get(ole.get("{"+REL+"}id"))
                    if target and file and file not in converted:
                        converted[file]=None
                        try:
                            if z.getinfo(file).file_size<=8*1024*1024:
                                result=subprocess.run([sys.executable,"-B","-X","utf8",str(Path(__file__).with_name("legacy_math.py"))],
                                    input=z.read(file),capture_output=True,timeout=15,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                                if result.returncode==0:
                                    converted[file]=ET.fromstring(result.stdout)
                        except (KeyError,OSError,ET.ParseError,subprocess.TimeoutExpired):
                            pass
                    math=converted.get(file)
                    if target and math is not None:
                        target.update(type="formula",text=input_for_omml(math),omml=ET.tostring(math,encoding="unicode"))
                    else:
                        warnings.add(f"第 {i+1} 页旧式公式 {meta.get('name','')} 未能解析为 OMML，请核对原外观。")
                if target and target.get("omml") and "original" in target:
                    target["original"].update({k:target[k] for k in ("type","text","omml")})
                if target and shape.tag.endswith("}sp") and not structured and equations:
                    warnings.add(f"第 {i+1} 页的 {target.get('name','')} 无法完整分段，已保留原外观及公式。")
                if target and equations and shape.find(".//{*}tbl") is not None and not structured:
                    target["pptTableLocked"]=True
                    warnings.add(f"第 {i+1} 页含复杂公式表格，保留原外观，不展开编辑。")
                media = [
                    e
                    for e in shape.iter()
                    if e.tag.rsplit("}", 1)[-1] in {"videoFile", "audioFile", "media"}
                ]
                if not media:
                    continue
                paths = [
                    local.get(e.get("{" + REL + "}embed") or e.get("{" + REL + "}link"))
                    for e in media
                ]
                file = next(
                    (p for p in paths if p and PurePosixPath(p).suffix.lower() in MIME),
                    None,
                )
                if not file or file not in z.NameToInfo or not target or z.getinfo(file).file_size > 256 * 1024**2:
                    warnings.add(f"第 {i + 1} 页的媒体以封面保留，未嵌入播放文件。")
                    continue
                mime = MIME[PurePosixPath(file).suffix.lower()]
                target["poster"] = target.get("asset", "")
                target["asset"] = store.asset(mime, z.read(file))
                target["type"] = mime.split("/")[0]
                target.pop("original", None)
            warnings.update(restore(slide_xml,slide,i+1))
            attach_motion(slide_xml,slide,i+1)
    return warnings


if __name__ == "__main__":
    # The embedded Python distribution does not automatically add the script
    # directory to sys.path, but includes the installed app folder.
    import json
    Path(sys.argv[2]).write_text(json.dumps(groups_for_export(Path(sys.argv[1]))),encoding="utf8")
