"""Verify originals for locating files. Recycle only confirmed Keye outputs."""
import ctypes
import hashlib
import os
import uuid
from contextlib import ExitStack

from portable import PackageReader, source_fingerprint


def verify_source(path, fingerprints):
    """Match the recorded import, including both browser and native newline handling."""
    if not path.is_absolute() or path.suffix.lower() not in {".html", ".htmlppt", ".ppt", ".pptx"}:
        raise ValueError("原文件路径无效")
    if path.is_symlink() or not path.is_file():
        raise ValueError("原文件已变更：" + str(path))
    from htmlppt import MAGIC
    with path.open("rb") as stream:
        binary = path.suffix.lower() in {".ppt", ".pptx"} or stream.read(4) == MAGIC
        if binary:
            stream.seek(0)
            candidates = [hashlib.file_digest(stream, "sha256").hexdigest()]
            if (path.suffix.lower() == ".htmlppt" and
                    source_fingerprint(path.name, [candidates[0], str(path.resolve()).casefold()]) in fingerprints):
                return
    if not binary:
        raw = path.read_bytes()
        if source_fingerprint(path.name,[hashlib.sha256(raw).hexdigest(),str(path.resolve()).casefold()]) in fingerprints:
            return
        html = raw.decode("utf-8-sig")
        normalized = html.replace("\r\n", "\n").replace("\r", "\n")
        candidates = [hashlib.sha256(value.encode("utf8")).hexdigest() for value in {html, normalized}]
    if any(source_fingerprint(path.name, [digest]) in fingerprints for digest in candidates):
        return
    if not binary:
        doc = PackageReader()
        doc.feed(html)
        if not doc.text and doc.articles:
            parts = []
            for i in range(1, len(doc.articles)+1):
                with (path.parent / "images" / f"{i:03}.png").open("rb") as stream:
                    parts.append(hashlib.file_digest(stream, "sha256").hexdigest())
            if any(source_fingerprint(path.name, [digest, *parts]) in fingerprints for digest in candidates):
                return
    raise ValueError("原文件内容已变化，请重新打开并确认：" + str(path))


def _check_output_path(path):
    if (not path.is_absolute() or path.suffix.lower() not in {".htmlppt", ".html"}
            or path.is_symlink() or not path.is_file() or path.resolve(strict=True) != path):
        raise ValueError("只能回收可页生成的 HTMLPPT 或 HTML 文件")


def verify_output(path, expected, fingerprints):
    _check_output_path(path)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != expected or not any(source_fingerprint(path.name, parts) in fingerprints
                                     for parts in ([digest], [digest, str(path).casefold()])):
        raise ValueError("生成文件已变化，请重新打开并确认：" + str(path))


def recycle_file(path):
    _check_output_path(path)
    if os.name != "nt":
        raise ValueError("此系统暂不支持移动到回收站")
    if str(path).startswith(("\\\\", "//")) or ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) != 3:
        raise ValueError("仅支持将本机固定磁盘上的文件移入回收站")
    ptr = ctypes.c_void_p
    out = ctypes.byref
    ole = ctypes.OleDLL("ole32")
    shell = ctypes.OleDLL("shell32")
    def guid(value):
        return ctypes.create_string_buffer(uuid.UUID(value).bytes_le)

    def method(obj, slot, result, *types):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ptr))).contents
        return ctypes.WINFUNCTYPE(result, ptr, *types)(table[slot])

    # IFileOperation slots follow shobjidl_core.h. FOFX_RECYCLEONDELETE requests
    # recycling explicitly; never retry a failed shell operation with unlink().
    with ExitStack() as cleanup:
        ole.CoInitializeEx(None, 2)
        cleanup.callback(ole.CoUninitialize)
        operation, item = ptr(), ptr()
        ole.CoCreateInstance(out(guid("3ad05575-8857-4850-9277-11b85bdb8e09")), None, 1,
                             out(guid("947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8")), out(operation))
        cleanup.callback(method(operation, 2, ctypes.c_ulong), operation)
        shell.SHCreateItemFromParsingName(str(path), None, out(guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")), out(item))
        cleanup.callback(method(item, 2, ctypes.c_ulong), item)
        def call(slot, types, *args):
            result = method(operation, slot, ctypes.c_long, *types)(operation, *args)
            if result < 0:
                raise OSError(f"Windows 回收站操作失败 (0x{result & 0xffffffff:08X})")
        # Recycle on delete, record undo, fail early, suppress progress and error dialogs.
        call(5, [ctypes.c_uint], 0x00080000 | 0x20000000 | 0x00100000 | 0x0400 | 0x0004 | 0x0010)
        call(18, [ptr, ptr], item, None)
        call(21, [])
        aborted = ctypes.c_int()
        call(22, [ctypes.POINTER(ctypes.c_int)], out(aborted))
        if aborted.value or path.exists():
            raise OSError("生成文件尚未移入系统回收站：" + str(path))
