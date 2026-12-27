"""Self-contained presentation import. Readers never call an Office installation."""
from __future__ import annotations

import hashlib
import math
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from deck import blank, check, asset_ids, validate
from ppt_native_images import image, equation, raster_size, texture_size

OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MAX_BYTES = 256 * 1024 * 1024
NATIVE_VERSION = 3


def signature(source):
    with source.open("rb") as stream:
        header = stream.read(8)
    if header[:4] == b"PK\x03\x04":
        return "pptx"
    if header == OLE:
        return "ppt"
    raise ValueError("无法读取 PPT 或 PPTX。请确认文件完整且未加密。")


class Materials:
    """Deduplicate large assets on disk. Workers never share a SQLite connection."""
    def __init__(self, root, progress, media_dir=None):
        self.root = root
        self.media_dir = media_dir
        self.decoder = None
        self.progress = progress
        self._lock = threading.RLock()
        self.files = {}
        self.rendered = {}
        self.total = 0
        self.cancelled = threading.Event()

    def check(self):
        if self.cancelled.is_set():
            raise InterruptedError("已停止导入")
        if hasattr(self.progress, "check"):
            self.progress.check()

    def put(self, mime, data):
        self.check()
        check(0 < len(data) <= MAX_BYTES, "素材过大或为空")
        digest = hashlib.sha256(data).hexdigest()
        with self._lock:
            if digest not in self.files:
                self.total += len(data)
                check(self.total <= 1024 ** 3, "单份文稿的内嵌素材超过 1 GiB")
                file = self.root / digest
                file.write_bytes(data)
                self.files[digest] = mime, file
        return digest

    def once(self, key, render):
        # The first worker publishes a small result (not the input/output bytes).
        # A concurrent request waits for that result instead of spawning a second
        # process. Unrelated assets continue to run outside the lock.
        self.check()
        with self._lock:
            result = self.rendered.get(key)
            owner = result is None
            if owner:
                result = self.rendered[key] = Future()
        if owner:
            try:
                result.set_result(render())
            except BaseException as exc:
                result.set_exception(exc)
                with self._lock:
                    self.rendered.pop(key, None)
                raise
        return result.result()

    def picture(self, data, w, h):
        # A metafile rendered for a thumbnail has too few pixels for a large
        # figure. Choosing the first occurrence made page order affect quality.
        vector = data[:2] in (b"\x01\x00", b"\x02\x00", b"\xd7\xcd")
        key = ("picture", hashlib.sha256(data).digest(), raster_size(w, h) if vector else None)
        return self.once(key, lambda: self.put(*(image(data, w, h, decoder=self.decoder) if self.decoder else image(data,w,h))))

    def tile(self, aid, sx=1, sy=1):
        with self.files[aid][1].open("rb") as stream:
            size = texture_size(stream.read(65536))
        return [round(size[0]*sx, 4), round(size[1]*sy, 4)] if size else None

    def formula(self, data):
        # Distinct OLE containers can hold the same equation. Cache only the content
        # that the equation parser consumes, scoped to this one conversion.
        from ppt_native_math import equation_stream
        try:
            raw = equation_stream(data)
        except (ImportError, OSError, ValueError, IndexError, TypeError, OverflowError):
            raw = None
        if not raw:
            return None
        key = ("formula", hashlib.sha256(raw).digest())
        return self.once(key, lambda: equation(data, decoder=self.decoder) if self.decoder else equation(data))

    def movie(self, data, suffix):
        from ppt_native_video import movie
        key = ("film", hashlib.sha256(data).digest(), suffix)
        def encode():
            fmt, raw = movie(data, suffix, self)
            return fmt, self.put(fmt, raw)
        return self.once(key, encode)

    def persist(self, store, deck):
        for digest in sorted(asset_ids(deck)):
            self.check()
            fmt, file = self.files[digest]
            check(store.asset(fmt, file.read_bytes()) == digest, "转换素材校验失败")


def pages(reader, materials, mode):
    # Only one pending page beyond the active one; keep ordering and cancellation deterministic.
    if mode == "serial" or reader.count == 1:
        for index in range(reader.count):
            materials.check()
            yield reader.page(index)
        return
    workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="keye-ppt")
    try:
        pending = [workers.submit(reader.page, k) for k in range(2)]
        for index in range(reader.count):
            materials.check()
            page = pending.pop(0).result()
            if index + 2 < reader.count:
                pending.append(workers.submit(reader.page, index + 2))
            yield page
    except BaseException:
        materials.cancelled.set()
        raise
    finally:
        workers.shutdown(wait=True, cancel_futures=True)


def assemble(source, title, mode, materials):
    """Build an editable document without opening a library or publishing files."""
    from ppt_native_ooxml import OpenXML
    progress = materials.progress
    check(mode in ("serial", "parallel"), "请选择串行或并行")
    check(0 < source.stat().st_size <= 2 * 1024**3, "演示文稿为空或超过 2 GiB")
    kind = signature(source)
    if progress:
        progress(3, "正在读取 " + kind.upper() + " 结构")
    Reader = OpenXML
    if kind == "ppt":
        from ppt_native_binary import Binary
        Reader = Binary
    from ppt_fast_child import Decoders
    with Decoders() as children:
        children.check = materials.check
        materials.decoder = children.request
        document = blank(title.strip()[:160] or "未命名幻灯片")
        document.update(slides={}, order=[], pptImportVersion=NATIVE_VERSION,
                        pptEngine="native", pptFormat=kind)
        warnings = set()
        try:
            with closing(Reader(source, materials)) as reader:
                check(0 < reader.count <= 2000, "未找到幻灯片或超过 2000 页")
                check(all(math.isfinite(v) and 20 <= v <= 10000 for v in (reader.width, reader.height)),
                      "无效的原始幻灯片尺寸")
                document.update(width=reader.width, height=reader.height)
                if progress:
                    progress(5, f"共 {reader.count} 页，正在还原对象")
                with closing(pages(reader, materials, mode)) as results:
                    for n, (page, messages) in enumerate(results, 1):
                        page_id = f"p{n}"
                        document["order"].append(page_id)
                        document["slides"][page_id] = page
                        warnings.update(messages)
                        if progress:
                            progress(5 + 86*n//reader.count, f"还原文字、图层和动画 · 第 {n} / {reader.count} 页")
                # Embedded fonts from the input are not a redistribution license.
                from ppt_fonts import apply_import_fonts
                apply_import_fonts(document)
                warnings.update(reader.messages)
        except (BadZipFile, ParseError, EOFError, RecursionError, UnicodeError) as err:
            raise ValueError("无法读取文稿结构，请检查文件是否完整或是否加密。") from err
        document["importReport"] = sorted(warnings)
        materials.check()
        validate(document)
        if progress:
            progress(93, "正在核对和保存素材")
        return document


def convert(store, source, title, *, mode="serial", fingerprint=None, refresh_key=None, progress=None, media_dir=None):
    """Only the caller may insert assets, refresh a working copy or commit an output."""
    from ppt_native_stream import FileDestination
    with TemporaryDirectory(prefix="keye-native-") as folder:
        materials = Materials(Path(folder), progress, media_dir)
        lane = getattr(progress, "native_lane", None)
        if mode == "auto":
            mode = "serial"
        if lane is not None and mode == "serial":
            document = lane.prepare(Path(source), title, materials)
        else:
            document = assemble(Path(source), title, mode, materials)
        materials.check()
        if isinstance(store, FileDestination):
            check(not refresh_key and not fingerprint, "文件直出不接受已有工作稿")
            return store.create(document, materials=materials)
        if hasattr(store, "prepare_write"):
            store.prepare_write()
        materials.persist(store, document)
        if progress:
            progress(98, "正在保存幻灯片数据")
        materials.check()
        if refresh_key is not None:
            return store.refresh_ppt_import(refresh_key, fingerprint, document)
        return store.create(document, fingerprint)
