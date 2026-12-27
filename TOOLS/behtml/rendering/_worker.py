"""One operation per interpreter. Invoked by path with -IB -X utf8."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    # Load only the sibling rendering package, without importing the MCP host.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "rendering"

from ._common import (MAX_PAGES, MAX_PDF, MAX_PIXELS, MAX_SIDE,
                     RenderError, local, require, remaining)


def inspect_pdf(path, page=None, scale=1.5, *, office=False):
    try:
        import pymupdf as fitz
    except ImportError:
        raise RenderError("no_pdf")
    fitz.TOOLS.mupdf_display_errors(False)
    fitz.TOOLS.mupdf_display_warnings(False)
    fitz.TOOLS.mupdf_warnings(reset=True)
    require(path.stat().st_size <= MAX_PDF, "limit")
    with path.open("rb") as file:
        require(file.read(5) == b"%PDF-", "bad_pdf")
        file.seek(max(0, path.stat().st_size - 4096))
        require(b"%%EOF" in file.read(), "bad_pdf")
    warnings = []
    with fitz.open(filename=str(path), filetype="pdf") as doc:
        require(doc.is_pdf and not doc.is_repaired, "bad_pdf")
        require(not doc.needs_pass and not doc.is_encrypted and
                not (doc.metadata or {}).get("encryption"), "encrypted")
        pages = doc.page_count
        require(pages > 0, "bad_pdf")
        require(pages <= MAX_PAGES, "limit")
        if office:
            # No attachments or automatic/external actions in the published derivative.
            require(doc.embfile_count() == 0, "unsafe")
            for i in range(1, doc.xref_length()):
                for key in ("S", "A/S", "OpenAction/S"):
                    action = doc.xref_get_key(i, key)[1]
                    require(action not in ("/Launch", "/JavaScript", "/GoToR", "/URI",
                                           "/ImportData", "/SubmitForm"), "unsafe")
            suspect = []
            for number, sheet in enumerate(doc, 1):
                text = sheet.get_text("text", flags=0)
                if "\ufffd" in text:
                    suspect.append(number)
                elif "¿" in text:
                    blocks = sheet.get_text("dict", flags=0)["blocks"]
                    if any("¿" in span["text"] and "opensymbol" in span["font"].lower()
                           for b in blocks for line in b.get("lines", []) for span in line["spans"]):
                        suspect.append(number)
            if suspect:
                sample = "、".join(str(x) for x in suspect[:10])
                warnings.append("请核对第 " + sample + (" 等" if len(suspect)>10 else "") + " 页的疑似异常字形。")
        if page is not None:
            require(1 <= page <= pages, "bad_page")
            current = doc.load_page(page - 1)
            width, height = current.rect.width, current.rect.height
            require(all(math.isfinite(v) and v > 0 for v in (width, height)), "bad_pdf")
            # Leave room for ceil rounding on both axes, including rotated media boxes.
            factor = min(scale, (MAX_SIDE - 1) / max(width, height),
                         math.sqrt((MAX_PIXELS - 2 * MAX_SIDE) / (width * height)))
            require(factor >= 1e-6, "bad_scale")
            pix = current.get_pixmap(matrix=fitz.Matrix(factor, factor),
                                     colorspace=fitz.csRGB, alpha=False, annots=True)
            require(0 < pix.width <= MAX_SIDE and 0 < pix.height <= MAX_SIDE and
                    pix.width * pix.height <= MAX_PIXELS, "limit")
            Path("page.png").write_bytes(pix.tobytes("png"))
        diagnostics = fitz.TOOLS.mupdf_warnings(reset=True).lower()
        require(not any(t in diagnostics for t in (
            "page tree", "claims to have", "cannot find page", "recursive page",
        )), "page_count")
        if diagnostics:
            warnings.append("PDF 解析器报告兼容性问题，请核对页面显示。")
    return {"pages": pages, "warnings": warnings}


def execute():
    if os.name != "nt":
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3,) * 2)
    request = json.loads(Path("request.json").read_text("utf-8"))
    path = local(request["source"])
    remaining(request["deadline"])
    if request["action"] == "word":
        from ._word import convert
        result = convert(path, local(request["exe"]), request["deadline"], request.get("budget",2))
        info = inspect_pdf(local("preview.pdf"), office=True)
        result["warnings"].extend(info["warnings"])
        result["pages"] = info["pages"]
        return result
    return inspect_pdf(path, request["page"], request["scale"])


if __name__ == "__main__":
    try:
        response = execute()
    except RenderError as exc:
        response = {"error": exc.code, "metrics": getattr(exc,"metrics",{})}
    except TimeoutError:
        response = {"error": "timeout"}
    except MemoryError:
        response = {"error": "limit"}
    except Exception:
        response = {"error": "bad_pdf" if not Path("office").exists() else "bad_word"}
    Path("receipt.json").write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
