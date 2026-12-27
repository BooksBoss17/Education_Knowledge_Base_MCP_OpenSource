"""Shared policy for local rendering. No native parser imports here."""
from __future__ import annotations

import math
import os
from pathlib import Path
import stat
import time

MIB = 1024 * 1024
MAX_PAGES = 10000
MAX_SIDE = 5000
MAX_PIXELS = 12_000_000
MAX_PDF = 1024 * MIB
MAX_WORD = 256 * MIB
MAX_SCRATCH = 2 * 1024 * MIB
ERRORS = {
    "bad_path": "只接受本机普通文件，不能经过链接、设备或网络目录。",
    "source_changed": "渲染期间原件发生变化，请重新核对来源版本。",
    "exists": "输出文件已存在，请使用新的 PDF 路径。",
    "bad_output": "需要一个新的本机 .pdf 输出路径。",
    "bad_engine": "未启用指定的排版引擎。当前只支持独立 LibreOffice。",
    "no_engine": "缺少可用的 LibreOffice，原稿已保留。",
    "no_pdf": "缺少可用的 PyMuPDF。",
    "bad_pdf": "PDF 不完整、损坏或格式不支持。",
    "encrypted": "文档已加密，无法预览。",
    "bad_word": "Word 文件格式与扩展名不符，或文档已损坏。",
    "unsafe": "文档包含无法安全渲染的活动、外部或异常内容。",
    "page_count": "PDF 页面树与声明的页数不一致。",
    "bad_page": "物理页码必须是从 1 开始且在文档范围内的整数。",
    "bad_scale": "缩放比例必须为有限的正数。",
    "bad_timeout": "超时时间必须为有限的正数。",
    "limit": "文件、页数或渲染资源超过安全上限。",
    "timeout": "本次渲染已超时。",
    "office": "LibreOffice 未能生成有效的 PDF。",
    "worker": "隔离渲染进程未能完成。",
    "io": "本机文件不可读或无法写入预览，请核对路径、权限与剩余空间。",
}


class RenderError(ValueError):
    """Only stable codes and generic text cross the public boundary."""
    def __init__(self, code):
        self.code = code if code in ERRORS else "worker"
        super().__init__(ERRORS[self.code])


def require(condition, code):
    if not condition:
        raise RenderError(code)


def number(value, code):
    require(type(value) in (float, int) and 0 < value <= 1e100 and math.isfinite(value), code)
    return float(value)


def local(path, output=False):
    """Reject remote paths before resolving or opening their components."""
    p = Path(path)
    require(".." not in p.parts and not str(p).startswith(("\\\\", "//")), "bad_path")
    if os.name == "nt":
        import ctypes
        require(not p.drive or p.is_absolute(), "bad_path")
        p = p.absolute()
        require(len(p.drive) == 2 and p.drive[1] == ":" and
                ctypes.windll.kernel32.GetDriveTypeW(p.anchor) == 3, "bad_path")
        require(all(part == part.rstrip(" .") and ":" not in part
                    for part in p.parts[1:]) and not p.is_reserved(), "bad_path")
    else:
        p = p.absolute()
    for part in reversed(p.parents):
        st = part.lstat()
        require(stat.S_ISDIR(st.st_mode) and not getattr(st, "st_file_attributes", 0) & 1024,
                "bad_path")
    if output:
        require(p.suffix.lower() == ".pdf", "bad_output")
        try:
            p.lstat()
        except FileNotFoundError:
            return p
        raise RenderError("exists")
    st = p.lstat()
    require(stat.S_ISREG(st.st_mode) and not getattr(st, "st_file_attributes", 0) & 1024,
            "bad_path")
    return p


def identity(p):
    st = p.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def monitor(work):
    total = 0
    stack = [work]
    while stack:
        try:
            entries = os.scandir(stack.pop())
        except FileNotFoundError:
            continue
        with entries:
            for entry in entries:
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                require(not getattr(st, "st_file_attributes", 0) & 1024, "unsafe")
                if stat.S_ISDIR(st.st_mode):
                    stack.append(entry.path)
                elif stat.S_ISREG(st.st_mode):
                    total += st.st_size
                    require(total <= MAX_SCRATCH, "limit")


def env_for(work):
    # Deliberately exclude credentials, script/plugin search paths and proxy credentials.
    result = {key: os.environ[key] for key in (
        "SystemRoot", "WINDIR", "SystemDrive", "COMSPEC", "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"
    ) if key in os.environ}
    for key in ("TMP", "TEMP", "TMPDIR", "HOME", "APPDATA", "LOCALAPPDATA", "USERPROFILE"):
        result[key] = str(work)
    if os.name == "nt":
        result["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32")
    return result


def remaining(deadline):
    t = deadline - time.monotonic()
    require(t > 0, "timeout")
    return t
