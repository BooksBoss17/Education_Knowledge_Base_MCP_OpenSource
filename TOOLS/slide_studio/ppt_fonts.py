"""Offline fallbacks for text that no longer has its original WPS appearance."""
import base64
from pathlib import Path

FONTS = {"Noto Sans SC": "NotoSansSC", "Noto Serif SC": "NotoSerifSC"}
ROOT = Path(__file__).resolve().parent / "ui/fonts"


def included_families(deck=None):
    families = set(FONTS)
    if deck is not None:
        families = set()
        for slide in deck["slides"].values():
            for obj in slide["elements"].values():
                if obj.get("richText") and (obj.get("richChanged") or not obj.get("asset")):
                    for p in obj["richText"]["paragraphs"]:
                        for r in p["runs"]:
                            font=r.get("font") or obj.get("font","")
                            if r["kind"]=="text" and font not in {"","system-ui","sans-serif","serif","monospace"}:
                                families.add("Noto Serif SC" if any(x in font.lower() for x in ("宋","仿宋","serif","simsun","fangsong","times","cambria","楷","kaiti")) else "Noto Sans SC")
                if not obj.get("text") or obj.get("type") not in {"text","rect","ellipse","arrow","table","chart"}:
                    continue
                if obj.get("asset") and obj.get("original") and all(obj.get(k)==v for k,v in obj["original"].items()):
                    continue
                font = obj.get("font", "")
                if font in {"","system-ui","sans-serif","serif","monospace"}:
                    continue
                families.add("Noto Serif SC" if any(x in font.lower() for x in ("宋","仿宋","serif","simsun","fangsong","times","cambria","楷","kaiti")) else "Noto Sans SC")
    return sorted(families)


def font_parts(family, embedded):
    name = FONTS[family]
    license_text = ""
    if embedded:
        license_text = "/* " + (ROOT / (name + "-OFL.txt")).read_text("utf8").replace("*/", "* /") + " */\n"
    return (license_text + f"@font-face{{font-family:'{family}';font-style:normal;font-weight:100 900;"
            + "font-display:swap;src:url('", ROOT / (name + ".ttf"), "') format('truetype')}")


def font_css(deck=None):
    rules = []
    for family in included_families(deck):
        before, file, after = font_parts(family, deck is not None)
        src = "/fonts/" + file.name
        if deck is not None:
            src = "data:font/ttf;base64," + base64.b64encode(file.read_bytes()).decode("ascii")
        rules.append(before + src + after)
    return "\n".join(rules)
