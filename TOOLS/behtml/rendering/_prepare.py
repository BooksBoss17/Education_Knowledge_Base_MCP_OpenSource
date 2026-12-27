"""Build a passive OOXML copy without extracting ZIP paths onto disk."""
from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack
import posixpath
from pathlib import PurePosixPath
import re
from urllib.parse import unquote
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from ._common import MIB, RenderError, require

_LINK = "已移除外部关系，未加载链接资源。仅有外链的内容可能缺失。"
_EMBED = "双关系图片使用文档内嵌副本，已禁用外链。"
_ACTIVE = "已移除宏、活动控件或嵌入程序，仅保留可用的静态预览。"
_FIELD = "部分动态域已停用，仅显示其缓存内容。"
_FONTS = "部分文档字体未在系统字库中匹配，可能发生替代或重新分页。"
_DOC = "旧 DOC 使用独立兼容转换，请核对字体、图形、公式和分页。"
_REL = ("http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "http://purl.oclc.org/ooxml/officeDocument/relationships")
_ACTIVE_NAMES = re.compile(r"(^|/)(?:activex|customui|macros|embeddings|webextensions|"
                           r"printersettings|vbaproject[^/]*|vbadata[^/]*)(?:/|$)", re.I)
_PASSIVE_FIELDS = {"PAGE", "NUMPAGES", "SECTION", "SECTIONPAGES", "SEQ", "REF", "STYLEREF",
                   "PAGEREF", "TOC", "EQ", "SYMBOL", "FORMTEXT", "FORMCHECKBOX", "FORMDROPDOWN"}
_DANGEROUS = re.compile(r"INCLUDEPICTURE|INCLUDETEXT|DDE(?:AUTO)?\b|\bLINK\s|DATABASE\s|"
                        r"MACROBUTTON|AUTOTEXTLIST|HYPERLINK\s|[a-z][a-z0-9+.-]{1,30}:/{1,2}"
                        r"|\\\\|javascript:|file:", re.I)
_MEDIA = {".png", ".jpg", ".jpeg", ".jpe", ".bmp", ".gif", ".emf", ".wmf", ".tif",
          ".tiff", ".webp", ".wdp", ".ico", ".odttf", ".ttf", ".otf", ".fntdata"}


def _parse(data):
    from lxml import etree as et
    parser = et.XMLParser(resolve_entities=False, no_network=True, load_dtd=False,
                          huge_tree=False, remove_comments=True, remove_pis=True)
    root = et.fromstring(data, parser)
    require(not root.getroottree().docinfo.doctype, "unsafe")
    return root


def _save(root):
    from lxml import etree as et
    return et.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)


def _tag(key):
    return key.rsplit("}", 1)[-1]


def _owner(name):
    if name == "_rels/.rels":
        return ""
    p = PurePosixPath(name)
    require(p.parent.name == "_rels" and p.name.endswith(".rels"), "unsafe")
    return str(p.parent.parent / p.name[:-5])


def _part(owner, target):
    # Resolve OPC paths only against package members. No filesystem or URL resolution.
    target = unquote(target).split("#", 1)[0]
    if not target or target.startswith("//") or any(c in target for c in "\\:%?\x00"):
        return None
    path = posixpath.normpath(posixpath.join(posixpath.dirname(owner), target)).lstrip("/")
    if path == ".." or path.startswith("../"):
        return None
    return path


def _check_zip(package):
    files, total, keys = {}, 0, set()
    require(len(package.infolist()) <= 16000, "limit")
    for f in package.infolist():
        name = f.filename
        require(name == f.orig_filename and len(name) <= 512 and "\\" not in name and
                ":" not in name and "%" not in name and not name.startswith("/") and
                all(p not in ("", ".", "..") for p in name.rstrip("/").split("/")), "unsafe")
        require(not f.flag_bits & 1, "encrypted")
        require(f.compress_type in (ZIP_STORED, ZIP_DEFLATED), "unsafe")
        require(name.casefold() not in keys, "unsafe")
        keys.add(name.casefold())
        total += f.file_size
        require(total <= 768 * MIB and f.file_size <= 128 * MIB, "limit")
        if not f.is_dir():
            files[name] = f
    require({"word/document.xml", "_rels/.rels", "[Content_Types].xml"} <= files.keys(), "bad_word")
    return files


def _clean_rels(package, files, skipped, warnings):
    removed = defaultdict(set)
    embed_ids = defaultdict(set)
    rels = {}
    for name in files:
        if not name.lower().endswith(".rels") or name in skipped:
            continue
        owner = _owner(name)
        root = _parse(package.read(name))
        require(_tag(root.tag) == "Relationships", "bad_word")
        ids = set()
        for rel in list(root):
            rid, target = rel.get("Id"), rel.get("Target", "")
            kind = rel.get("Type", "").rsplit("/", 1)[-1].lower()
            require(_tag(rel.tag) == "Relationship" and rid and rid not in ids, "bad_word")
            ids.add(rid)
            part = _part(owner, target)
            active = part in skipped or kind in {
                "vbaproject", "vbadata", "control", "oleobject", "package", "afchunk",
                "attachedtemplate", "externallink", "webextension", "activexcontrolbinary",
            }
            linked = rel.get("TargetMode", "Internal") != "Internal" or not part or part not in files
            if active or linked:
                root.remove(rel)
                removed[owner].add(rid)
                if kind != "printersettings":
                    warnings.add(_ACTIVE if active else _LINK)
            elif kind == "image":
                embed_ids[owner].add(rid)
        rels[name] = _save(root)
    return rels, removed, embed_ids


def _remove(el):
    parent = el.getparent()
    require(parent is not None, "unsafe")
    parent.remove(el)


def _safe_field(text):
    tokens = text.split()
    return bool(tokens and tokens[0].upper() in _PASSIVE_FIELDS and not _DANGEROUS.search(text))


def _fields(root, warnings):
    # A field instruction can be split across runs. Preserve its cached result.
    groups, stack = [], []
    for e in root.iter():
        tag = _tag(e.tag)
        if tag == "fldChar":
            kind = next((v for k, v in e.attrib.items() if _tag(k) == "fldCharType"), "")
            if kind == "begin":
                groups.append([])
                stack.append(groups[-1])
            elif kind == "end" and stack:
                stack.pop()
        elif tag in ("instrText", "delInstrText"):
            if stack:
                stack[-1].append(e)
            else:
                groups.append([e])
    for group in groups:
        if group and not _safe_field("".join(e.text or "" for e in group)):
            for e in group:
                e.text = " "
            warnings.add(_FIELD)


def _clean_xml(data, name, skipped, blocked, embeds, warnings, fonts):
    root = _parse(data)
    _fields(root, warnings)
    has_math = False
    if name == "word/document.xml":
        require(root.tag in ("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document",
                             "{http://purl.oclc.org/ooxml/wordprocessingml/main}document"), "bad_word")
    for e in list(root.iter()):
        tag = _tag(e.tag)
        if e.tag in ("{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath",
                     "{http://purl.oclc.org/ooxml/officeDocument/math}oMath"):
            has_math = True
        if tag == "Override":
            if e.get("PartName", "").lstrip("/") in skipped:
                _remove(e)
                continue
            if "macroEnabled" in e.get("ContentType", ""):
                require(e.get("PartName") == "/word/document.xml", "unsafe")
                e.set("ContentType", "application/vnd.openxmlformats-officedocument."
                      "wordprocessingml.document.main+xml")
                warnings.add(_ACTIVE)
        if tag in {"OLEObject", "oleObject", "control", "altChunk", "attachedTemplate", "mailMerge",
                   "subDoc", "externalLink", "ddeLink", "movie", "printerSettings",
                   "externalData", "webExtension", "updateFields", "dataBinding"}:
            _remove(e)
            if tag not in ("updateFields", "printerSettings"):
                warnings.add(_ACTIVE)
            continue
        if tag == "object" and any(_tag(c.tag) == "shape" for c in e):
            # Preserve the VML shape + rendered metafile without the original OLE object.
            e.tag = e.tag.rsplit("}", 1)[0] + "}pict"
        if tag == "rFonts":
            fonts.update(v for k, v in e.attrib.items() if _tag(k) in ("ascii", "hAnsi", "eastAsia", "cs"))
        if tag == "blip":
            if any(e.get(f"{{{ns}}}embed") in embeds for ns in _REL) and any(
                    _tag(k) == "link" for k in e.attrib):
                warnings.add(_EMBED)
        for k, value in list(e.attrib.items()):
            key = _tag(k)
            ns = k[1:].split("}")[0] if k.startswith("{") else ""
            if key == "instr" and tag == "fldSimple":
                if not _safe_field(value):
                    e.set(k, " ")
                    warnings.add(_FIELD)
            if (ns in _REL or key == "relid") and value in blocked:
                del e.attrib[k]
            elif key.lower() in ("href", "src", "base", "poster", "movie", "codebase") and not value.startswith("#"):
                del e.attrib[k]
                warnings.add(_LINK)
            elif key == "link" and tag == "blip":
                del e.attrib[k]
                warnings.add(_LINK)
            elif key.lower().startswith("on") and tag.lower() in ("shape", "image", "svg"):
                del e.attrib[k]
            elif re.search(r"url\s*\(\s*[^#\s]", value, re.I):
                raise RenderError("unsafe")
        if tag.lower() in {"script", "iframe", "foreignobject", "applet", "embed"}:
            raise RenderError("unsafe")
    if name.lower().endswith(".svg"):
        for el in root.iter():
            require(not (_tag(el.tag) == "style" and el.text and
                         re.search(r"@import|url\s*\(", el.text, re.I)), "unsafe")
    if has_math and name.startswith("word/"):
        from ._math_compat import prepare_equation, M
        for math in list(root.iter(M+"oMath")):
            if prepare_equation(math):
                warnings.add("原生公式使用兼容排版，原文件保持不变，请核对运算符和上下标。")
    return _save(root), has_math


def _missing_font(fonts):
    import ctypes as c
    if not fonts:
        return False
    user = c.windll.user32
    gdi = c.windll.gdi32
    user.GetDC.restype = c.c_void_p
    dc = c.c_void_p(user.GetDC(None))
    if not dc:
        return True
    try:
        callback = c.WINFUNCTYPE(c.c_int, c.c_void_p, c.c_void_p, c.c_uint, c.c_ssize_t)
        matched = False

        @callback
        def mark(*_):
            nonlocal matched
            matched = True
            return 0

        if len(fonts) > 256:
            return True
        for font in fonts:
            if not font:
                continue
            matched = False
            gdi.EnumFontFamiliesW(dc, font, mark, 0)
            if not matched:
                return True
        return False
    finally:
        user.ReleaseDC(None, dc)


def prepare_docx(source, dest):
    warnings, fonts = set(), set()
    has_math = False
    from ._png_crc import verified_package
    with ExitStack() as stack:
        original = stack.enter_context(ZipFile(source))
        files = _check_zip(original)
        package, count = verified_package(original, stack, dest.parent, _parse)
        if count:
            files = _check_zip(package)
            warnings.add(f"已独立核验 {count} 个内嵌 PNG，并仅在预览副本中重建缺失的 ZIP CRC。请核对图像。")
        out = stack.enter_context(ZipFile(dest, "x", compression=ZIP_DEFLATED, compresslevel=2))
        skipped = {n for n in files if _ACTIVE_NAMES.search(n)}
        if any("printersettings" not in n.lower() for n in skipped):
            warnings.add(_ACTIVE)
        rels, removed, images = _clean_rels(package, files, skipped, warnings)
        for name in files:
            if name in skipped:
                continue
            ext = PurePosixPath(name).suffix.lower()
            if name in rels:
                value = rels[name]
            elif ext in (".xml", ".vml", ".svg"):
                value, part_math = _clean_xml(package.read(name), name, skipped, removed[name],
                                   images[name], warnings, fonts)
                has_math |= part_math and name.startswith("word/")
            elif ext in _MEDIA:
                value = package.read(name)
                require(not value.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0")), "unsafe")
                require(not value.lstrip(b"\xef\xbb\xbf \t\n\r").startswith(b"<"), "unsafe")
            else:
                raise RenderError("unsafe")
            out.writestr(name, value)
    if _missing_font(fonts):
        warnings.add(_FONTS)
    return sorted(warnings), has_math


def prepare_doc(raw):
    import olefile
    with olefile.OleFileIO(raw, raise_defects=olefile.DEFECT_INCORRECT) as ole:
        require(ole.exists("WordDocument") and
                (ole.exists("1Table") or ole.exists("0Table")), "bad_word")
        header = ole.openstream("WordDocument").read(32)
        require(len(header) == 32 and header[:2] == b"\xec\xa5", "bad_word")
        flags = int.from_bytes(header[10:12], "little")
        require(not flags & 0x8100, "encrypted")
        require(not flags & 1, "unsafe")
        for entry in ole.listdir(streams=True, storages=True):
            require(len(entry) == 1 and entry[0].casefold() in {
                "worddocument", "0table", "1table", "data", "\x05summaryinformation",
                "\x05documentsummaryinformation", "\x01compobj", "\x01ole",
            }, "unsafe")
        # Legacy fields/relationships cannot be safely rewritten. Reject rather than refresh.
        for entry in ole.listdir():
            content = ole.openstream(entry).read()
            folded = content.replace(b"\0", b"").lower()
            require(not any(item in folded for item in (
                b"://", b"file:", b"\\\\", b"include", b"ddeauto", b"dde ", b" link ",
                b"hyperlink ", b"macrobutton", b"database ", b"vba", b"autoopen",
            )), "unsafe")
    return [_DOC], False
