"""Isolated parser. Its only response is a fixed token or two bounded integers."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _limits import enter
    from _source import source_identity
    from _match import Line, candidate, normalized, _UNCERTAIN
else:
    from ._limits import enter
    from ._source import source_identity
    from ._match import Line, candidate, normalized, _UNCERTAIN


def _check(ok):
    if not ok:
        raise ValueError()


def _dark(color):
    return min((color >> 16) & 255, (color >> 8) & 255, color & 255) < 205


def _unobstructed(bounds, covers):
    x0, y0, x1, y1 = bounds
    area = (x1 - x0) * (y1 - y0)
    for a, b, c, d in covers:
        overlap = max(0, min(c, x1) - max(a, x0)) * max(0, min(d, y1) - max(b, y0))
        if overlap > .05 * area:
            return False
    return True


def _page(page, flags):
    width, height = page.cropbox.width, page.cropbox.height
    _check(all(math.isfinite(v) and 0 < v <= 30000 for v in (width, height)))
    operations = page.get_bboxlog()
    _check(len(operations) <= 50000)
    covers = []
    seen_text = False
    raster_area = 0
    for kind, bounds in operations:
        _check(kind != "ignore-text")
        seen_text |= kind in ("fill-text", "stroke-text")
        if kind in ("fill-image", "fill-shade", "fill-path"):
            a, b, c, d = bounds
            size = max(0, min(c, width) - max(a, 0)) * max(0, min(d, height) - max(b, 0))
            # A large raster plus selectable text is not evidence of reliable native text.
            if kind == "fill-image":
                raster_area += size
                _check(raster_area < .40 * width * height)
            if seen_text and size > 20:
                covers.append(bounds)
    _check(len(covers) <= 2000)
    rows = []
    for block in page.get_text("dict", flags=flags)["blocks"]:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            spans = line["spans"]
            text = normalized("".join(span["text"] for span in spans))
            if not text:
                continue
            _check(len(text) <= 8192 and not _UNCERTAIN.search(text))
            _check(not any("glyphless" in span["font"].lower() or span["alpha"] == 0
                           for span in spans if span["text"].strip()))
            box = line["bbox"]
            x0, y0, x1, y1 = box
            _check(all(math.isfinite(v) for v in box))
            center = (y0 + y1) / (2 * height)
            margin = (center < .07 or center > .925 or
                      (center > .85 and re.fullmatch(r"[-—]?(?:第)?\d{1,4}(?:页)?[-—]?", text)))
            dx, dy = line["dir"]
            reliable = (
                not page.rotation and not line["wmode"] and dx > .999 and abs(dy) < .01
                and .07 <= center <= .88 and 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
                and all(6 <= span["size"] <= 38 and span["alpha"] >= 230
                        and span["char_flags"] & 24 and _dark(span["color"])
                        and not (span["flags"] & 1)
                        for span in spans if span["text"].strip())
                and all(b["bbox"][0] - a["bbox"][2] < .045 * width
                        for a, b in zip(spans, spans[1:]))
                and _unobstructed(box, covers)
            )
            rows.append(Line(page.number + 1, text, x0 / width, y0 / height,
                             x1 / width, y1 / height, reliable, bool(margin)))
            _check(len(rows) <= 1500)
    if not rows:
        _check(not operations)
    return sorted(rows, key=lambda row: (row.center(), row.left))


def locate_in_pdf(path, needle):
    import pymupdf as fitz

    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
    fitz.TOOLS.mupdf_warnings(reset=True)
    with path.open("rb") as stream:
        _check(stream.read(5) == b"%PDF-")
        stream.seek(max(0, path.stat().st_size - 4096))
        _check(b"%%EOF" in stream.read())
    flags = ((fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES &
              ~fitz.TEXT_USE_CID_FOR_UNKNOWN_UNICODE) | fitz.TEXT_IGNORE_ACTUALTEXT)
    rows = []
    chars = 0
    with fitz.open(filename=str(path), filetype="pdf") as document:
        _check(document.is_pdf and not document.is_repaired and not document.needs_pass
               and not document.is_encrypted and not (document.metadata or {}).get("encryption")
               and 0 < document.page_count <= 1000 and not document.get_ocgs())
        for page in document:
            lines = _page(page, flags)
            rows.extend(lines)
            chars += sum(len(line.text) for line in lines)
            _check(len(rows) <= 50000 and chars <= 2_000_000)
            _check(not fitz.TOOLS.mupdf_warnings(reset=True))
    return candidate(rows, needle)


def main():
    try:
        enter()
        request = sys.stdin.buffer.read(65537)
        _check(len(request) <= 65536)
        source, stamp, needle = json.loads(request)
        path, before = source_identity(source)
        _check(tuple(stamp) == before)
        match = locate_in_pdf(path, needle)
        _check(source_identity(path)[1] == before)
        if match:
            return f"hit {match[0]} {match[1]}".encode("ascii")
    except Exception:
        pass
    return b"none"


if __name__ == "__main__":
    sys.stdout.buffer.write(main())
