"""Bundled open fonts. Only this fixed catalog can supply new PPT imports."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import struct
import zlib

ROOT = Path(__file__).resolve().parent / "ui/fonts"
SANS, SERIF = "Noto Sans SC", "Noto Serif SC"
KAI, BRUSH = "LXGW WenKai", "Ma Shan Zheng"
LATIN, COMIC, MATH = "Carlito", "Comic Neue", "STIX Two Math"
FONTS = {SANS:"NotoSansSC", SERIF:"NotoSerifSC", KAI:"LXGWWenKai",
         BRUSH:"MaShanZheng", LATIN:"Carlito", COMIC:"ComicNeue", MATH:"STIXTwoMath"}
STYLES = {(False,False):"Regular", (True,False):"Bold",
          (False,True):"Italic", (True,True):"BoldItalic"}
CJK = {SANS, SERIF, KAI, BRUSH}
LATIN_FACES = {LATIN, COMIC}
GENERIC = {"", "system-ui", "sans-serif", "serif", "monospace"}
# Includes common fields, numbered lists, units and operator labels.
EXTRA = set(range(32,127)) | set(map(ord,"，。！？（）【】、：；“”‘’％℃°×÷±−·…—→•▪●➢πΔωαβθ√²³"))
CATALOG = json.loads((ROOT / "open-fonts.json").read_text(encoding="utf8"))


def _key(name):
    return "".join((name or "").strip().lstrip("@").casefold().split())


ALIASES = {_key(name): name for name in FONTS}
for _family, _names in (
    (SANS, ("微软雅黑","微软雅黑 Light","Microsoft YaHei","Microsoft YaHei Light",
            "黑体","SimHei","等线","DengXian","华文细黑","STXihei","思源黑体")),
    (SERIF, ("宋体","新宋体","SimSun","NSimSun","仿宋","仿宋_GB2312","FangSong",
             "华文仿宋","STFangsong","思源宋体","Times New Roman","Book Antiqua",
             "Constantia","Cambria","serif")),
    (KAI, ("华文楷体","STKaiti","楷体","KaiTi","楷体_GB2312","霞鹜文楷","霞鶩文楷")),
    (BRUSH, ("华文行楷","STXingkai","华文新魏","STXinwei","马善政毛笔楷书")),
    (LATIN, ("Calibri","Calibri Light","Arial","Verdana","Tahoma","Bahnschrift Condensed")),
    (COMIC, ("Comic Sans MS",)),
    (MATH, ("Cambria Math",)),
):
    ALIASES.update({_key(n):_family for n in _names})


def replacement(name):
    """A name is only a typography hint, never authorization to load its file."""
    return ALIASES.get(_key(name), SANS)


def apply_import_fonts(deck):
    """Apply once to new native or WPS layers. Never rewrite a user's saved deck."""
    def visit(node):
        if isinstance(node, list):
            for item in node:
                visit(item)
        elif isinstance(node, dict):
            for k, v in node.items():
                if k in ("font","latin","bulletFont","symbol") and isinstance(v,str) and v:
                    node[k] = replacement(v)
                elif isinstance(v,(dict,list)):
                    visit(v)
    for slide in deck["slides"].values():
        for obj in slide["elements"].values():
            if obj.get("text") or obj.get("richText") or obj.get("type") in ("text","table","formula","chart"):
                visit(obj)
                if not obj.get("font"):
                    obj["font"] = SANS


def _faces(family):
    if family in LATIN_FACES:
        return list(STYLES)
    return [(False, False)]


def _filename(family, style):
    stem = FONTS[family]
    if family not in (SANS,SERIF):
        stem += "-" + STYLES[style]
    return stem + ".ttf"


FONT_FILES = frozenset(_filename(name,style) for name in FONTS for style in _faces(name))


def _plan(deck):
    """Collect glyphs by face across all slides, including hidden and animated objects."""
    if deck is None:
        return {(name,style):set() for name in FONTS for style in _faces(name)}
    plan = {}

    def add(name, chars, style):
        if name in GENERIC:
            return
        # Imported PPTs are already normalized. Manual selections and older decks
        # still use the system-first CSS stack in rich-text.js.
        if name in FONTS:
            face = name
        elif _key(name) in {"arial","calibri","cambria","couriernew","宋体","simsun","timesnewroman"}:
            face = SERIF
        elif any(k in _key(name) for k in ("宋","serif","simsun","fangsong","times","cambria","楷","kaiti")):
            face = SERIF if name != "Times New Roman, Microsoft YaHei" else SANS
        else:
            face = SANS
        plan.setdefault((face,style if face in LATIN_FACES else (False,False)),set()).update(chars)
        # Match the fallback at the end of the corresponding CSS stack.
        if face not in (SANS,SERIF):
            plan.setdefault((SANS,(False,False)),set()).update(chars)

    def collect(node, chars, families, style):
        if isinstance(node, list):
            for child in node:
                collect(child, chars, families, style)
        elif isinstance(node,dict):
            weight = bool(node.get("bold",style[0])),bool(node.get("italic",style[1]))
            if node.get("kind")=="math" or node.get("type")=="formula":
                families.add((MATH,(False,False)))
            for key, value in node.items():
                if key in ("font","latin","bulletFont") and isinstance(value,str):
                    families.add((value,weight))
                elif key in ("series","pptLines") and isinstance(value,list):
                    for text in value:
                        if isinstance(text,str):
                            chars.update(map(ord,text))
                elif key in ("text","bullet","label","title","omml") and isinstance(value,str):
                    chars.update(map(ord,value))
                    chars.update(map(ord,value.upper()))
                elif isinstance(value,(dict,list)):
                    collect(value,chars,families,weight)

    for slide in deck["slides"].values():
        for obj in slide["elements"].values():
            if not (obj.get("text") or obj.get("richText") or obj.get("type") in ("formula","table","chart")):
                continue
            if (obj.get("asset") and obj.get("original") and not obj.get("richChanged")
                    and all(obj.get(k)==v for k,v in obj["original"].items())):
                continue
            chars, families = set(),set()
            collect(obj,chars,families,(False,False))
            if obj.get("richText"):
                # A styled run can inherit its family from the enclosing object.
                for para in obj["richText"].get("paragraphs",[]):
                    for run in para["runs"]:
                        families.add((run.get("font",obj.get("font","")),
                                      (bool(run.get("bold",obj.get("bold"))), bool(run.get("italic")))))
            # Plain text sometimes contains subscript digits or math alphabets
            # outside the Noto SC character maps. Cover them offline as well.
            if any(0x2070 <= code <= 0x209f or 0x1d400 <= code <= 0x1d7ff
                   or 0x27c0 <= code <= 0x27ef or 0x2a00 <= code <= 0x2aff
                   for code in chars):
                families.add((MATH,(False,False)))
            for face,style in families:
                add(face,chars,style)
    return plan


def included_families(deck=None):
    return sorted({family for family,style in _plan(deck)})


def _woff(ttf, *, full=False):
    """Lossless WOFF. Full Latin faces also retain the original physical table order."""
    flavor, count = struct.unpack_from(">4sH",ttf)
    if flavor != b"\0\1\0\0" or not 0<count<=256:
        raise ValueError("无效的内置字体")
    start = 44 + 20*count
    directory, body = [], bytearray()
    size = 12 + 16*count
    entries = [struct.unpack_from(">4sIII", ttf, 12+16*idx) for idx in range(count)]
    if full:
        entries.sort(key=lambda item: item[2])
    for tag, checksum, offset, length in entries:
        if full and offset != size:
            raise ValueError("西文字体表布局与清单不符")
        block = ttf[offset:offset+length]
        if len(block)!=length:
            raise ValueError("内置字体内容不完整")
        packed = zlib.compress(block, 6)
        if len(packed)>=length:
            packed = block
        directory.append(struct.pack(">4sIIII",tag,start+len(body),len(packed),length,checksum))
        body.extend(packed)
        body.extend(b"\0"*(-len(body)%4))
        size += length + (-length%4)
    return struct.pack(">4s4sIHHIHHIIIII", b"wOFF",flavor,start+len(body),count,0,size,
                       1,0,0,0,0,0,0) + b"".join(sorted(directory)) + body


def _web_data(family, path, chars):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=CATALOG[path.name]["sha256"]:
        raise ValueError("内置字体与许可清单不一致：" + path.name)
    if family in CJK:
        try:
            import uharfbuzz as hb
        except ImportError:
            # Development interpreters without the optional subsetter retain full OFL faces.
            return raw,"ttf","truetype"
        face = hb.Face(raw)
        subset = hb.SubsetInput()
        subset.unicode_set.update(sorted(chars|EXTRA))
        # Retain copyright, license and license URL in the web font as well as CSS.
        subset.name_id_set.update([0,13,14])
        small = hb.subset(face, subset)
        coverage, after = face.unicodes, small.unicodes
        if not small.glyph_count or any(c in coverage and c not in after for c in chars):
            raise ValueError("内置字体裁剪后缺字：" + family)
        return _woff(small.blob.data),"woff","woff"
    if family in LATIN_FACES:
        # Full, catalog-verified OFL faces. Keep all glyphs, shaping, names and license tables.
        return _woff(raw, full=True), "woff", "woff"
    # Keep the original complete STIX Two Math file.
    return raw,"ttf","truetype"


def font_rules(deck=None):
    embedded = deck is not None
    for (family,style),chars in sorted(_plan(deck).items()):
        file = _filename(family,style)
        weight = "100 900" if family in (SANS,SERIF) else ("700" if style[0] else "400")
        italic = "italic" if style[1] else "normal"
        name = FONTS[family]
        prefix = ""
        fmt = "truetype"
        url = "/fonts/" + file
        if embedded:
            data, suffix, fmt = _web_data(family,ROOT/file,chars)
            notice = ROOT/(name+"-OFL.txt")
            raw = notice.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=CATALOG[file]["license_sha256"]:
                raise ValueError("字体许可与清单不一致：" + name)
            prefix = "/* " + raw.decode("utf8").replace("*/","* /") + " */\n"
            url = "data:font/" + suffix + ";base64," + base64.b64encode(data).decode("ascii")
        yield (prefix + f"@font-face{{font-family:'{family}';font-style:{italic};font-weight:{weight};"
               f"font-display:swap;src:url('{url}') format('{fmt}')}}")


def font_css(deck=None):
    return "\n".join(font_rules(deck))
