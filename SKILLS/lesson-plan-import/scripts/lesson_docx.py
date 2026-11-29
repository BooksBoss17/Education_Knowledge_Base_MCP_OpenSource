"""Read lesson-plan Word tables with native math and visible picture occurrences."""

import hashlib
import html
import posixpath
import re
import zipfile
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

from lxml import etree
from bemarkdown.formula import convert_omml
from bemarkdown.native_api import word_picture_input

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def xml(archive, part):
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    node = etree.fromstring(archive.read(part), parser)
    if node.getroottree().docinfo.doctype:
        raise ValueError("Unsupported DOCX document type declaration")
    return node


def label(cell):
    return "".join(cell.itertext(W + "t")).strip()


def escape(text):
    return re.sub(r"([\\\[\]*_#$\x60|~])", r"\\\1", html.escape(text, quote=False))


class Reader:
    def __init__(self, archive, output, scratch, edits):
        self.edits = dict(edits)
        self.archive = archive
        self.output = output
        self.scratch = scratch
        self.units = []
        self.formulas = []
        self.images = []
        self.counters = Counter()
        self.lists = {}
        if "word/numbering.xml" in archive.namelist():
            numbering = xml(archive, "word/numbering.xml")
            for num in numbering.findall(W + "num"):
                ref = num.find(W + "abstractNumId").get(W + "val")
                levels = numbering.findall(
                    f"{W}abstractNum[@{W}abstractNumId='{ref}']/{W}lvl"
                )
                if len(levels) == 1 and num.find(W + "lvlOverride") is None:
                    lvl = levels[0]
                    self.lists[num.get(W + "numId")] = (
                        lvl.find(W + "numFmt").get(W + "val"),
                        lvl.find(W + "lvlText").get(W + "val"),
                        int(lvl.find(W + "start").get(W + "val")),
                    )
        self.rels = {}
        part = "word/_rels/document.xml.rels"
        if part in archive.namelist():
            self.rels = {rel.get("Id"): rel for rel in xml(archive, part)}

    def picture(self, node, anchor):
        refs = node.findall(".//" + A + "blip")
        if len(refs) != 1:
            raise ValueError(f"{anchor}: complex drawing requires source review")
        rid = refs[0].get(R + "embed")
        rel = self.rels.get(rid)
        if (
            rel is None
            or rel.get("TargetMode") == "External"
            or not rel.get("Type", "").endswith("/image")
        ):
            raise ValueError(f"{anchor}: unsupported image relationship")
        part = posixpath.normpath(posixpath.join("word", unquote(rel.get("Target"))))
        if not part.startswith("word/media/"):
            raise ValueError(f"{anchor}: image outside word/media")
        raw = self.archive.read(part)
        suffix = Path(part).suffix.lower()
        seq = len(self.images) + 1
        original = self.scratch / f"original-{seq}{suffix}"
        original.write_bytes(raw)
        visible, receipt = word_picture_input(original, [node], self.scratch, seq, rid)
        name = f"assets/figure-{seq:03d}.png"
        (self.output / name).write_bytes(visible.read_bytes())
        self.images.append(
            dict(
                anchor=anchor,
                part=part,
                relationship=rid,
                file=name,
                source_sha256=digest(raw),
                sha256=receipt["sha256"],
                crop_box=receipt["crop_box"],
                original_size=receipt["original_size"],
                rendered_size=receipt["rendered_size"],
            )
        )
        return f"![图 {seq}]({name})"

    def inline(self, node, anchor):
        tag = node.tag
        if not isinstance(tag, str):
            return ""
        if tag == W + "t":
            return escape(node.text or "")
        if tag in (W + "tab", W + "br", W + "cr"):
            return "　" if tag == W + "tab" else "<br>"
        if tag == M + "oMath":
            formula = convert_omml(node)
            if not formula.latex:
                raise ValueError(f"{anchor}: OMML conversion failed")
            self.formulas.append(
                dict(
                    anchor=anchor,
                    latex=formula.latex,
                    xml_sha256=digest(etree.tostring(node, method="c14n")),
                )
            )
            return "$" + formula.latex + "$"
        if tag == W + "drawing":
            return self.picture(node, anchor)
        if tag in (
            W + "pPr",
            W + "rPr",
            W + "bookmarkStart",
            W + "bookmarkEnd",
            W + "proofErr",
            W + "lastRenderedPageBreak",
            M + "oMathParaPr",
        ):
            return ""
        if tag not in (W + "r", M + "oMathPara"):
            raise ValueError(
                f"{anchor}: unsupported inline content {etree.QName(node).localname}"
            )
        body = "".join(self.inline(child, anchor) for child in node)
        vertical = node.find(W + "rPr/" + W + "vertAlign")
        if vertical is not None and body:
            wrap = {"superscript": "sup", "subscript": "sub"}.get(
                vertical.get(W + "val")
            )
            if wrap:
                body = f"<{wrap}>{body}</{wrap}>"
        return body

    def paragraph(self, node, anchor):
        body = "".join(self.inline(child, anchor) for child in node)
        number = node.find(W + "pPr/" + W + "numPr/" + W + "numId")
        if number is not None and number.get(W + "val") != "0":
            key = number.get(W + "val")
            fmt, pattern, start = self.lists.get(key, (None, None, None))
            if fmt != "decimal" or "%1" not in pattern:
                raise ValueError(f"{anchor}: list numbering requires review")
            body = pattern.replace("%1", str(start + self.counters[key])) + " " + body
            self.counters[key] += 1
        prior = body
        edit = self.edits.pop(anchor, None)
        if edit is not None:
            if (
                edit.get("old") != body
                or not isinstance(edit.get("new"), str)
                or not edit["new"].strip()
                or not isinstance(edit.get("reason"), str)
                or not edit["reason"].strip()
            ):
                raise ValueError(
                    f"{anchor}: correction must match the original paragraph and state its basis"
                )
            images = re.compile(r"!\[[^\]]*\]\(assets/[^)]+\)")
            if images.findall(body) != images.findall(edit["new"]):
                raise ValueError(
                    f"{anchor}: correction changes source image references"
                )
            body = edit["new"]
        unit = dict(anchor=anchor, markdown=body)
        if edit is not None:
            unit.update(original_markdown=prior, correction_reason=edit["reason"])
        self.units.append(unit)
        return body

    def cell(self, cell, anchor):
        lines = []
        for n, para in enumerate(cell.findall(W + "p"), 1):
            loc = f"{anchor}-p{n}"
            text = self.paragraph(para, loc)
            if text.strip():
                lines.append(text)
        return "\n\n".join(lines)


def read_lesson(path, output, scratch, edits):
    """Return Markdown and traceability. Unsupported structures stop before publication."""
    (output / "assets").mkdir()
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(set(names)) != len(names):
            raise ValueError("Duplicate DOCX part")
        reader = Reader(archive, output, scratch, edits)
        body = xml(archive, "word/document.xml").find(W + "body")
        lines, stages, title = [], [], None
        tables = 0
        margins = {}
        for part in names:
            if re.fullmatch(r"word/(header|footer)\d+\.xml", part):
                hdr = xml(archive, part)
                margins[part] = dict(
                    text="".join(hdr.itertext(W + "t")),
                    sha256=digest(archive.read(part)),
                )
            if re.fullmatch(r"word/(?:footnotes|endnotes)\.xml", part):
                n = xml(archive, part)
                if any(
                    child.get(W + "type") not in ("separator", "continuationSeparator")
                    for child in n
                ):
                    raise ValueError(
                        "Footnote or endnote content requires a reviewed conversion"
                    )
        for blockno, block in enumerate(body, 1):
            if not isinstance(block.tag, str) or block.tag == W + "sectPr":
                continue
            if block.tag == W + "p":
                anchor = f"body-p{blockno}"
                text = reader.paragraph(block, anchor)
                if text.strip():
                    lines.append(text)
                continue
            if block.tag != W + "tbl":
                raise ValueError(
                    "Unsupported body block: " + etree.QName(block).localname
                )
            tables += 1
            if any(
                node.tag
                in (
                    W + "gridBefore",
                    W + "gridAfter",
                    W + "hMerge",
                    W + "tblGridChange",
                    W + "cellMerge",
                )
                for node in block.iter()
            ):
                raise ValueError("Irregular table grid requires layout review")
            if block.findall(".//" + W + "tbl"):
                raise ValueError("Nested lesson tables require a reviewed conversion")
            if any(
                child.tag not in (W + "tblPr", W + "tblGrid", W + "tr")
                for child in block
                if isinstance(child.tag, str)
            ):
                raise ValueError("Table contains unhandled rows or tracked changes")
            columns = {}
            merges = {}
            section = ""
            for rowno, row in enumerate(block.findall(W + "tr"), 1):
                rid = f"t{tables}-r{rowno}"
                if any(
                    child.tag not in (W + "trPr", W + "tblPrEx", W + "tc")
                    for child in row
                    if isinstance(child.tag, str)
                ):
                    raise ValueError(f"{rid}: unhandled row content")
                cells = row.findall(W + "tc")
                if not cells or any(
                    c.tag not in (W + "p", W + "tcPr")
                    for cell in cells
                    for c in cell
                    if isinstance(c.tag, str)
                ):
                    raise ValueError(f"{rid}: unsupported table cell contents")
                positions = []
                values = []
                labels = []
                column = 1
                next_merges = {}
                for cellno, cell in enumerate(cells, 1):
                    key = f"{rid}-c{cellno}"
                    positions.append(column)
                    span = cell.find(W + "tcPr/" + W + "gridSpan")
                    width = int(span.get(W + "val")) if span is not None else 1
                    content = reader.cell(cell, key)
                    # Recover a short vertical heading split into one character per paragraph.
                    if cellno == 1 and re.fullmatch(
                        r"[\u3400-\u9fff](?:\n\n[\u3400-\u9fff]){1,11}", content
                    ):
                        content = content.replace("\n", "")
                    merge = cell.find(W + "tcPr/" + W + "vMerge")
                    if merge is not None and columns:
                        raise ValueError(
                            f"{key}: vertically merged process rows require layout review"
                        )
                    if merge is not None:
                        if merge.get(W + "val", "continue") == "continue":
                            if column not in merges or content.strip():
                                raise ValueError(f"{key}: ambiguous merged cell")
                            content = merges[column]
                        next_merges[column] = content
                    values.append(content)
                    labels.append(label(cell))
                    column += width
                merges = next_merges
                stage_labels = {"教学环节", "教学步骤", "教学流程"}
                header = next((name for name in labels if name in stage_labels), None)
                if header and len(labels) > 1:
                    if not all(labels) or len(set(labels)) != len(labels):
                        raise ValueError(f"{rid}: ambiguous process headers")
                    stage_column = header
                    columns = dict(zip(positions, labels))
                    continue
                if len(cells) == 1:
                    columns = {}
                    if labels[0] in (
                        "教学过程",
                        "板书设计",
                        "教学反思",
                        "作业设计",
                        "课后作业",
                    ):
                        section = labels[0]
                        lines.append("## " + values[0])
                    else:
                        lines.append(values[0])
                    continue
                if columns:
                    if set(positions) != set(columns):
                        raise ValueError(
                            f"{rid}: process cells do not match header spans"
                        )
                    roles = {columns[c]: v for c, v in zip(positions, values)}
                    name = roles.pop(stage_column)
                    anchor = f"stage-{len(stages) + 1:02d}"
                    stages.append(
                        dict(
                            id=anchor,
                            title=name,
                            source_row=rid,
                            columns=columns.copy(),
                        )
                    )
                    lines.extend([f'<a id="{anchor}"></a>', "### " + name])
                    for role, content in roles.items():
                        lines.extend(["**" + escape(role) + "**", content])
                else:
                    first, *rest = values
                    if labels[0] == "课题" and len(rest) == 1:
                        title = labels[-1]
                        if rest[0] != escape(title):
                            lines.append("课题：" + rest[0])
                    else:
                        if first != section or not section:
                            lines.append("## " + first)
                            section = first
                        if len(rest) > 1:
                            lines.append("### " + rest.pop(0))
                        lines.extend(rest)
        if reader.edits:
            raise ValueError("Unknown correction anchor: " + next(iter(reader.edits)))
        if not title or not stages:
            raise ValueError("未识别课题与教学环节。保留原件，改走结构复核。")
        if not all(s["title"].strip() for s in stages):
            raise ValueError("教学环节名称缺失，需回源确认")
        for part, margin in margins.items():
            if margin["text"].strip():
                lines.append(
                    "页眉文字：" + escape(margin["text"])
                    if "/header" in part
                    else "页脚文字：" + escape(margin["text"])
                )
        return "# " + escape(title) + "\n\n" + "\n\n".join(
            s for s in lines if s.strip()
        ) + "\n", dict(
            title=title,
            stages=stages,
            paragraphs=reader.units,
            formulas=reader.formulas,
            images=reader.images,
            page_margins=margins,
        )
