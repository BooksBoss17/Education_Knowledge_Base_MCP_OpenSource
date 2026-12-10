"""Resolve embedded, browser-playable media using presentation order and OOXML relationships."""

import posixpath
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from equations import NS as MATH, input_for_omml
from pptx_motion import attach_motion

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


def attach(store, deck, source):
    warnings = set()
    with ZipFile(source) as z:
        doc = "ppt/presentation.xml"
        links = relations(z, doc)
        root = ET.fromstring(z.read(doc))
        for i, page_ref in enumerate(root.findall("./{*}sldIdLst/{*}sldId")):
            if i >= len(deck["order"]):
                break
            part = links[page_ref.get("{" + REL + "}id")]
            local = relations(z, part)
            slide = deck["slides"][deck["order"][i]]
            slide_xml = ET.fromstring(z.read(part))
            attach_motion(slide_xml, slide, i + 1)
            shapes = slide_xml.find(".//{*}spTree")
            if shapes is None:
                continue
            for shape in shapes.iter():
                if shape.tag.rsplit("}",1)[-1] not in {"sp","pic","graphicFrame","cxnSp"}:
                    continue
                meta = shape.find("./*/{*}cNvPr")
                if meta is None:
                    continue
                target = slide["elements"].get(f"s{i + 1}-" + meta.get("id", ""))
                equations = shape.findall(f".//{{{MATH}}}oMath")
                # A text box may mix prose and math. Keep its WPS appearance in that case.
                if (target and len(equations) == 1 and shape.tag.endswith("}sp") and
                        not any((t.text or "").strip() for t in shape.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/main}r/{http://schemas.openxmlformats.org/drawingml/2006/main}t"))):
                    target.update(type="formula", text=input_for_omml(equations[0]),
                                  omml=ET.tostring(equations[0], encoding="unicode"))
                    if "original" in target:
                        target["original"].update(type="formula", text=target["text"])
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
                if not file or not target or z.getinfo(file).file_size > 256 * 1024**2:
                    warnings.add(f"第 {i + 1} 页的媒体以封面保留，未嵌入播放文件。")
                    continue
                mime = MIME[PurePosixPath(file).suffix.lower()]
                target["poster"] = target.get("asset", "")
                target["asset"] = store.asset(mime, z.read(file))
                target["type"] = mime.split("/")[0]
                target.pop("original", None)
    return warnings
