"""Knowledge-workspace file operations. The host supplies every authorized root."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import zipfile

from deck import check
from import_queue import ImportJob, ImportQueue, ImportStore, MAX_FILES, PRESENTATIONS
from portable import export_suffix, filename, import_ppt
from ppt_native_stream import stream_offline
from htmlppt import stream_htmlppt
from save_as import ConversionOutput
from studio import convert_presentation, import_path


class Access:
    def __init__(self, workspace, roots):
        # The host resolved these grants at connection time. Re-resolving an
        # input root would follow a later redirect or fail on an unplugged drive.
        self.workspace = Path(workspace)
        self.roots = tuple(Path(root) for root in roots)
        check(self.workspace in self.roots and all(p.is_absolute() for p in self.roots),
              "知识库工作区未获授权")
        check(self.workspace.resolve(strict=True) == self.workspace, "知识库工作区不能重定向")

    def _path(self, value, *, output=False):
        check(isinstance(value, str) and value.strip() and "\0" not in value, "文件路径无效")
        path = Path(value)
        if os.name == "nt":
            check(not any(":" in part for part in path.parts if part != path.anchor), "文件路径无效")
        resolved = (self.workspace / path).resolve()
        scope = (self.workspace,) if output else self.roots
        check(any(resolved.is_relative_to(root) for root in scope), "幻灯片路径超出配置的目录")
        return resolved

    def source(self, name):
        src = self._path(name)
        if src.suffix.lower() in {".html", ".htmlppt"}:
            images = self._path(str(src.parent / "images"))
            if images.is_dir():
                for image in images.glob("[0-9]*.png"):
                    self._path(str(image))
        return src

    def directory(self, name):
        target = self._path(name, output=True)
        check(target.is_dir(), "请选择工作区内已有的导出目录")
        return target

    def destination(self, folder, name):
        dest = folder / name
        check(self._path(str(dest), output=True) == dest and not dest.is_symlink(), "输出路径不能重定向")
        return dest


class _WindowsText:
    """Mirror the desktop text-mode writer without buffering the document."""
    def __init__(self, output):
        self.output = output
        self.sha = hashlib.sha256()

    def write(self, chunk):
        data = chunk.replace(b"\n", b"\r\n")
        self.output.write(data)
        self.sha.update(data)


def _same(old, new, digest, archive):
    if archive:
        with zipfile.ZipFile(old) as a, zipfile.ZipFile(new) as b:
            if a.namelist() != b.namelist():
                return False
            for name in a.namelist():
                if a.getinfo(name).file_size != b.getinfo(name).file_size:
                    return False
                with a.open(name) as x, b.open(name) as y:
                    if not _equal_streams(x, y):
                        return False
        return True
    with old.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() == digest:
            return True
    if old.suffix.lower() == ".htmlppt":
        return False
    # Older Windows exports used CRLF for the player shell.
    with old.open("r", encoding="utf8") as x, new.open("r", encoding="utf8") as y:
        return _equal_streams(x, y)


def _equal_streams(x, y):
    while True:
        part = x.read(256 * 1024)
        if part != y.read(256 * 1024):
            return False
        if not part:
            return True


def export_document(store, access, args, *, archive=False):
    """One captured revision, verified in a sibling temp file before publication."""
    key = args["id"]
    folder = access.directory(args["directory"])
    state = store.state(key)
    doc = state["deck"]
    suffix = ".zip" if archive else export_suffix(args)
    dest = access.destination(folder, filename(doc["title"], suffix))
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".keye-", dir=folder, delete=False) as f:
            tmp = Path(f.name)
            if archive:
                from package_deck import package
                data = package(store, key)
                f.write(data)
                digest = hashlib.sha256(data).hexdigest()
            else:
                with store.db() as db:
                    db.execute("BEGIN")
                    if suffix == ".htmlppt":
                        digest = stream_htmlppt(f, db, doc)
                    elif os.name == "nt" and doc.get("pptEngine") != "native":
                        # Existing HTML and component decks use text-mode line
                        # endings. Native PPT conversion has a canonical byte stream.
                        text = _WindowsText(f)
                        stream_offline(text, db, doc)
                        digest = text.sha.hexdigest()
                    else:
                        digest = stream_offline(f, db, doc)
        check(access.destination(folder, dest.name) == dest, "输出目录已改变")
        existed = os.path.lexists(dest)
        if existed:
            check(dest.is_file() and _same(dest, tmp, digest, archive), "导出目标已存在且内容不同，请选择新目录")
        with ConversionOutput() as publication, store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            rev = db.execute("SELECT revision FROM decks WHERE id=?", (key,)).fetchone()
            check(rev and rev[0] == state["revision"], "导出期间幻灯片已更改，请重试")
            if not existed:
                publication.publish(tmp, dest, digest)
            if not archive:
                db.execute("INSERT OR REPLACE INTO disk_locations VALUES(?,?,?)", (key, str(dest), "导出文件"))
                store.log_change(db, key, "导出", str(dest))
            elif not existed:
                store.log_change(db, key, "导出文件包", str(dest))
        return {"file": str(dest)}
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _parse(access, args):
    check(args.keys() <= {"path", "paths", "operation", "directory", "engine", "mode", "local_video", "reuse"},
          "不支持的导入参数")
    batch = "paths" in args
    check(batch != ("path" in args), "请在 path 和 paths 中选择一项")
    paths = args["paths"] if batch else [args["path"]]
    check(isinstance(paths, list) and 0 < len(paths) <= MAX_FILES, f"一次可处理 1 至 {MAX_FILES} 份文稿")
    sources = [access.source(p) for p in paths]
    op = args.get("operation", "import")
    engine = args.get("engine", "native")
    mode = args.get("mode", "auto")
    video, reuse = args.get("local_video", False), args.get("reuse", False)
    check(op in ("import", "convert"), "请选择 import 或 convert")
    check(engine in ("native", "wps"), "请选择 native 或 wps")
    check(mode in ("auto", "serial", "parallel"), "请选择 auto、serial 或 parallel")
    check(type(video) is bool and type(reuse) is bool, "请使用布尔值")
    check(not video or engine == "native", "同目录视频仅适用于原生转换")
    check((op == "convert") == ("directory" in args), "仅转换文件时须提供 directory，加入库时无需指定")
    check(not reuse or op == "import", "仅加入库时可复用工作稿")
    if batch or op == "convert" or engine != "native" or mode != "auto" or video or reuse:
        check(all(f.suffix.lower() in PRESENTATIONS for f in sources), "批处理和转换选项仅支持 PPT 或 PPTX")
    directory = access.directory(args["directory"]) if op == "convert" else None
    return sources, batch, directory, dict(pptMode=mode, pptEngine=engine, pptLocalVideo=video)


def import_documents(store, access, args, cancel=None):
    sources, batch, directory, prefs = _parse(access, args)
    if not batch and sources[0].suffix.lower() not in PRESENTATIONS:
        return {"id": import_path(store, sources[0])}

    def run(job):
        src = access.source(str(job.source))
        check(src == job.source and src.is_file(), "文稿不存在或已移动")
        options = dict(ppt_mode=prefs["pptMode"], ppt_engine=prefs["pptEngine"],
                       local_video=prefs["pptLocalVideo"], progress=job)
        if directory:
            check(access.directory(str(directory)) == directory, "输出目录已变化")
            dest = _new_file(access, directory, src.stem)
            report = convert_presentation(src, dest, **options)
            return {"file": str(dest), "report": report}
        with store.db() as db:
            scoped = ImportStore(store, db, job)
            key = import_ppt(scoped, src, reopen=args.get("reuse", False), **options)
            if args.get("reuse"):
                scoped.remember_source(key, src)
            else:
                scoped.remember_disk_file(key, src, "导入文件")
            job.seal()
            return {"id": key}

    with tempfile.TemporaryDirectory(prefix="keye-queue-") as scratch:
        queue = ImportQueue(run, Path(scratch), preferences=lambda: prefs,
                            storage=lambda _: [directory or store.path.parent])
        jobs = [ImportJob(queue, source, "convert" if directory else "open") for source in sources]
        try:
            if not cancel or not cancel.is_file():
                queue.submit(jobs)
                while (worker := queue.worker) is not None:
                    worker.join(.1)
                    if cancel and cancel.is_file():
                        queue.change("cancel", [job.id for job in jobs])
                        break
            else:
                for job in jobs:
                    job.cancel()
        finally:
            queue.close()

    if not batch:
        check(jobs[0].state == "done", jobs[0].detail)
        return jobs[0].result
    results = []
    for index, job in enumerate(jobs):
        item = dict(index=index, name=job.source.name, state=job.state)
        if job.result:
            item.update(job.result)
        elif job.state != "done":
            item["detail"] = job.detail
        results.append(item)
    return {"results": results, "completed": sum(j.state == "done" for j in jobs),
            "failed": sum(j.state == "failed" for j in jobs), "cancelled": sum(j.state == "cancelled" for j in jobs)}


def _new_file(access, directory, title):
    stem = filename(title, "")
    for n in range(1, 10001):
        name = stem + ("" if n == 1 else f" ({n})") + ".htmlppt"
        if not os.path.lexists(directory / name):
            return access.destination(directory, name)
    raise ValueError("重名文件过多，请换一个转换目录")
