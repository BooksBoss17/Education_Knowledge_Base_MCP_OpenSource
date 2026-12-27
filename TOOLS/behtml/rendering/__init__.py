"""Local preview engine. No Office automation, OCR or model dependencies."""
from __future__ import annotations

from importlib import metadata
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from ._common import (MAX_PAGES, MAX_PDF, MAX_PIXELS, MAX_SIDE, MAX_WORD, MIB,
                      RenderError, env_for, identity, local, monitor, number, remaining, require)

__all__ = ("probe", "render_word", "pdf_info", "pdf_page", "RenderError")
_WORKER = Path(__file__).with_name("_worker.py").absolute()
_VERSION = "1.0.3"


def _version(name):
    try:
        return metadata.version(name)
    except (ImportError, OSError, ValueError):
        return None


def _office():
    if os.name != "nt":
        return None
    setting = os.environ.get("EKB_BEHTML_SOFFICE")
    # Never search the current directory or implicitly fall back from an explicit setting.
    candidates = ([Path(setting)] if setting is not None else
                  [Path(os.environ[k]) / "LibreOffice/program/soffice.exe"
                   for k in ("ProgramFiles", "ProgramFiles(x86)") if k in os.environ])
    for p in candidates:
        try:
            if not p.is_absolute() or p.name.lower() != "soffice.exe":
                continue
            local(p)
            for f in ("soffice.bin", "version.ini", "bootstrap.ini", "mergedlo.dll"):
                local(p.with_name(f))
            return p
        except (OSError, ValueError):
            continue
    return None


def _engine_version(exe):
    if not exe:
        return None
    try:
        import ctypes as c
        ver = c.WinDLL("version")
        size = ver.GetFileVersionInfoSizeW(str(exe), None)
        buf = c.create_string_buffer(size)
        info, count = c.POINTER(c.c_uint32)(), c.c_uint32()
        if size and ver.GetFileVersionInfoW(str(exe), 0, size, buf) and ver.VerQueryValueW(
                buf, "\\", c.byref(info), c.byref(count)) and count.value >= 16:
            return ".".join(str(n) for v in (info[2], info[3]) for n in (v >> 16, v & 65535))
    except (AttributeError, OSError, ValueError):
        pass
    return "unknown"


def _font_id():
    if os.name != "nt":
        return None
    try:
        root = Path(os.environ["SystemRoot"]) / "Fonts"
        h = hashlib.sha256()
        for p in sorted(root.iterdir()):
            st = p.lstat()
            h.update(f"{p.name}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
        return h.hexdigest()
    except (OSError, KeyError):
        return None


def probe():
    """Report discovery, not a successful conversion. Does not start Office."""
    exe = _office()
    versions = {name: _version(name) for name in ("PyMuPDF", "lxml", "olefile", "Pillow")}
    pdf = bool(versions["PyMuPDF"])
    docx, doc = (bool(exe and pdf and versions[name]) for name in ("lxml", "olefile"))
    build = None
    if exe:
        try:
            text = exe.with_name("version.ini").read_text("utf-8-sig")
            match = re.search(r"(?mi)^buildid=([a-f0-9]{7,64})$", text)
            build = match.group(1) if match else None
        except (OSError, UnicodeError):
            pass
    return {
        "version": _VERSION, "engine": "libreoffice" if exe else None,
        "available": doc and docx, "word_available": doc or docx, "pdf_available": pdf,
        "doc": doc, "docx": docx, "pdf": pdf, "wps": False,
        "libreoffice": {"available": bool(exe), "version": _engine_version(exe), "build": build},
        "dependencies": versions, "system_fonts_fingerprint": _font_id(),
        "limits": {"pages": MAX_PAGES, "side": MAX_SIDE, "pixels": MAX_PIXELS,
                   "word_bytes": MAX_WORD, "pdf_bytes": MAX_PDF},
    }


def _public(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except RenderError:
            raise
        except (TimeoutError, subprocess.TimeoutExpired):
            code = "timeout"
        except FileExistsError:
            code = "exists"
        except OSError:
            code = "io"
        except Exception:
            code = "worker"
        raise RenderError(code)
    return guarded


def _worker(work, action, source, deadline, **params):
    request = dict(action=action, source=str(source), deadline=deadline, **params)
    (work / "request.json").write_text(json.dumps(request, allow_nan=False), encoding="utf-8")
    cmd = [sys.executable, "-IB", "-X", "utf8", str(_WORKER)]
    env = env_for(work)
    if os.name == "nt":
        from ._windows import run
        rc, peak = run(cmd, work, env, deadline, max_processes=4 if action == "word" else 2,
                       monitor=lambda: monitor(work), budget=params.get("budget",2))
    else:
        rc = subprocess.run(cmd, cwd=work, env=env, timeout=remaining(deadline),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL).returncode
        peak = None
    require(rc == 0, "worker")
    monitor(work)
    receipt = local(work / "receipt.json")
    require(receipt.stat().st_size <= 16384, "worker")
    result = json.loads(receipt.read_text("utf-8"))
    if "error" in result:
        err=RenderError(result["error"])
        err.metrics={**result.get("metrics",{}),"worker_exit":rc,"job_peak_commit_bytes":peak}
        raise err
    require(1 <= result["pages"] <= MAX_PAGES and isinstance(result["warnings"], list), "worker")
    if action == "word":
        result["job_peak_commit_bytes"] = peak
    return result


def _pdf(source, page=None, scale=1.5):
    p = local(source)
    before = identity(p)
    require(before[2] <= MAX_PDF, "limit")
    with tempfile.TemporaryDirectory(prefix="bh-pdf-") as tmp:
        work = Path(tmp)
        result = _worker(work, "pdf", p, time.monotonic() + 60, page=page, scale=scale)
        require(identity(p) == before, "source_changed")
        if page is None:
            return result
        png = local(work / "page.png")
        require(png.stat().st_size <= 48 * MIB, "limit")
        data = png.read_bytes()
        require(data.startswith(b"\x89PNG\r\n\x1a\n"), "bad_pdf")
        return data


@_public
def pdf_info(source: Path):
    return _pdf(source)


@_public
def pdf_page(source: Path, page: int, *, scale=1.5):
    require(type(page) is int and page >= 1, "bad_page")
    return _pdf(source, page, number(scale, "bad_scale"))


@_public
def render_word(source: Path, output: Path, *, engine="auto", timeout=180, budget=2):
    deadline = time.monotonic() + number(timeout, "bad_timeout")
    require(isinstance(engine, str) and engine.lower() in ("auto", "libreoffice"), "bad_engine")
    target, p = local(output, output=True), local(source)
    require(p.suffix.lower() in (".doc", ".docx"), "bad_word")
    before = identity(p)
    require(before[2] <= MAX_WORD, "limit")
    exe = _office()
    require(exe is not None, "no_engine")
    # Keep Office's deeply nested profile under the process-local temporary
    # root. Catalog destinations already contain a full digest and generation ID.
    with tempfile.TemporaryDirectory(prefix="bh-") as tmp:
        work = Path(tmp)
        require(type(budget)is int and budget in (2,6),"limit")
        result = _worker(work, "word", p, deadline, exe=str(exe), budget=budget)
        pdf = local(work / "preview.pdf")
        require(identity(local(p)) == before, "source_changed")
        remaining(deadline)
        local(target, output=True)
        # On Windows rename cannot replace an existing destination, even in a race.
        fd, pending = tempfile.mkstemp(prefix=".bh-", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as dst, pdf.open("rb") as src:
                while data := src.read(MIB):
                    remaining(deadline)
                    dst.write(data)
            with local(p).open("rb") as check:
                require(hashlib.file_digest(check, "sha256").hexdigest() == result["source_sha256"],
                        "source_changed")
            require(identity(local(p)) == before, "source_changed")
            remaining(deadline)
            os.rename(pending, target)
        finally:
            Path(pending).unlink(missing_ok=True)
    return result

