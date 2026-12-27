"""Conservative physical-page hints for a single authorised PDF and question stem."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from ._limits import owner
from ._match import query
from ._source import source_identity

__all__ = ["locate"]
VERSION = "1.0.0"
_WORKER = Path(__file__).resolve().with_name("_worker.py")


def _invoke(path, stamp, needle, deadline):
    env = {k: os.environ[k] for k in (
        "SystemRoot", "WINDIR", "SystemDrive", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
        "TEMP", "TMP", "TMPDIR",
    ) if k in os.environ}
    if os.name == "nt":
        env["PATH"] = str(Path(env["SystemRoot"]) / "System32")
    # No pathname or question text on the command line or in files, logs or caches.
    request = json.dumps([str(path), stamp, needle], ensure_ascii=False).encode("utf-8")
    if len(request) > 65536:
        raise ValueError()
    process = None
    try:
        with owner() as job:
            env["BEHTML_LOCATOR_JOB"] = job
            if time.monotonic() >= deadline:
                raise TimeoutError()
            process = subprocess.Popen(
                [sys.executable, "-IB", "-X", "utf8", str(_WORKER)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                env=env, cwd=_WORKER.parent, close_fds=True)
            output, _ = process.communicate(request, timeout=max(0, deadline - time.monotonic()))
            if process.returncode or time.monotonic() >= deadline:
                raise ValueError()
            return output
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=2)
            for pipe in (process.stdin, process.stdout):
                pipe.close()


def _document():
    return {"precision": "document", "basis": "没有足够的唯一、连续、可见文字证据，请核对原卷。"}


def locate(source: Path, snippet: str, *, timeout=25) -> dict:
    """Return a page candidate or a document fallback. No boxes or verbatim evidence."""
    try:
        if type(timeout) not in (int, float) or not 0 < timeout or not math.isfinite(timeout):
            return _document()
        deadline = time.monotonic() + min(timeout, 60)
        needle = query(snippet)
        if not needle:
            return _document()
        path, stamp = source_identity(source)
        raw = _invoke(path, stamp, needle, deadline)
        hit = re.fullmatch(rb"hit ([1-9][0-9]{0,3}) ([1-9][0-9]{0,3})", raw)
        if not hit or source_identity(path)[1] != stamp or time.monotonic() >= deadline:
            return _document()
        first, last = map(int, hit.groups())
        if first <= last <= first + 1 and last <= 1000:
            return {"precision": "page_candidate", "first": first, "last": last,
                    "basis": "题干文字在可见正文中连续且唯一匹配，按 PDF 物理页定位，未核准坐标。"}
    except Exception:
        # Never propagate parser diagnostics, document identities, paths or query fragments.
        pass
    return _document()
