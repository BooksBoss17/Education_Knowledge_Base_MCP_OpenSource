"""Window-scoped imports. Only the worker runs WPS; navigation does not own the work."""
from __future__ import annotations

from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import hashlib
import hmac
import json
import os
import sqlite3
from pathlib import Path
import tempfile
import threading
import time

import ppt_schedule as scheduling
from ppt_worker import NativeLane

from deck import check, uid
from store import Store

PRESENTATIONS = {".ppt", ".pptx"}
DOCUMENTS = PRESENTATIONS | {".html", ".htmlppt"}
ACTIVE = {"queued", "running", "cancelling", "saving"}
MAX_FILES = 200
MAX_SIZE = 512 * 1024**2
reserved = getattr(os.path, "isreserved", lambda name: Path(name).is_reserved())


class ImportJob:
    def __init__(self, queue, source, mode, *, upload=None, save_file=True):
        self.queue, self.source, self.mode = queue, source, mode
        self.id = uid()
        self.upload = upload
        self.save_file = save_file
        self.state, self.detail, self.percent = "queued", "等待导入", 0
        self.result = None
        self.preferences = self.native_lane = self.cost = self.family = None
        self.automatic = self.owns_writer = False
        self.skips = 0
        self.schedule = None
        self.renderer = None
        self.watchdog = None

    def snapshot(self):
        return dict(id=self.id, name=self.source.name, mode=self.mode, state=self.state,
                    detail=self.detail, progress=self.percent, result=self.result, schedule=self.schedule)

    def check(self):
        if self.state == "cancelling":
            raise CancelledError()

    def __call__(self, percent, detail):
        with self.queue.lock:
            # The PowerShell loop must unwind its finally block and close its own copy.
            if self.renderer and self.state == "cancelling":
                return
            self.check()
            self.percent, self.detail = max(self.percent, percent), detail

    def reserve_writer(self, db):
        """Bound SQLite lock waits so cancellation works even during another edit."""
        if not self.owns_writer:
            while not self.queue.writer.acquire(timeout=.1):
                self(self.percent, "等待保存幻灯片数据")
            self.owns_writer = True
        self.check()
        if db.in_transaction:
            return
        timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
        until = time.monotonic() + timeout / 1000
        try:
            db.execute("PRAGMA busy_timeout = 125")
            while True:
                self.check()
                try:
                    db.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as exc:
                    if (getattr(exc, "sqlite_errorcode", 0) & 255) != sqlite3.SQLITE_BUSY:
                        raise
                    self(self.percent, "幻灯片库正忙，等待保存")
                    if time.monotonic() >= until:
                        raise ValueError("幻灯片库仍在使用，请稍后重试") from exc
        finally:
            db.execute(f"PRAGMA busy_timeout = {timeout}")
        self.check()

    def seal(self):
        """Only the final atomic publish/commit can win a race against cancellation."""
        with self.queue.lock:
            self.check()
            self.state, self.detail = "saving", "正在完成保存"

    @contextmanager
    def rendering(self, process, folder):
        with self.queue.lock:
            self.renderer = (process, Path(folder) / "cancel.request")
            if self.state == "cancelling":
                self._stop_renderer()
        try:
            yield
        finally:
            with self.queue.lock:
                if self.watchdog:
                    self.watchdog.cancel()
                    self.watchdog = None
                self.renderer = None
                self.check()

    def _stop_renderer(self):
        process, flag = self.renderer
        try:
            flag.touch()
        except OSError:
            pass

        def timeout():
            # A blocked COM call cannot read the flag. Never terminate WPS or other users' processes.
            with self.queue.lock:
                if self.renderer and self.renderer[0] is process and process.poll() is None:
                    process.kill()

        self.watchdog = threading.Timer(6, timeout)
        self.watchdog.daemon = True
        self.watchdog.start()

    def cancel(self):
        if self.state == "queued":
            self.state, self.detail = "cancelled", "已取消"
            self.cleanup()
        elif self.state == "running":
            self.state, self.detail = "cancelling", "正在取消…"
            if self.renderer:
                self._stop_renderer()

    def cleanup(self):
        if self.owns_writer:
            self.owns_writer = False
            self.queue.writer.release()
        self.native_lane = None
        if self.upload:
            self.upload.cleanup()
            self.upload = None


class ImportStore(Store):
    """Share a single rollback boundary for assets, versions and source links.

    No transaction is started while waiting for WPS. Acquire the database at
    the first write. The parent context owns the connection and commit.
    """
    def __init__(self, store, connection, job):
        self.path, self.connection, self.job = store.path, connection, job

    def db(self):
        self.job.check()
        return nullcontext(self.connection)

    def prepare_write(self):
        self.job.reserve_writer(self.connection)

    def asset(self, mime, content, *, connection=None):
        self.prepare_write()
        return super().asset(mime, content, connection=connection)

    def create(self, deck, fingerprint=None, *, actor="导入", connection=None):
        self.prepare_write()
        return super().create(deck, fingerprint, actor=actor, connection=connection)

    def refresh_ppt_import(self, key, fingerprint, deck):
        self.prepare_write()
        return super().refresh_ppt_import(key, fingerprint, deck)


class ImportQueue:
    def __init__(self, run, spool, *, preferences=None, storage=None):
        self.run, self.spool = run, spool
        self.preferences = preferences
        self.storage = storage
        self.governor = scheduling.Governor()
        self.writer = threading.Lock()
        self.wake = threading.Event()
        self.processes = True
        self.blocked_since = None
        self.lock = threading.RLock()
        self.jobs = {}
        self.worker = None
        self.closed = False

    def submit(self, jobs):
        with self.lock:
            check(not self.closed, "可页正在关闭")
            count = sum(j.state in ACTIVE for j in self.jobs.values())
            check(0 < len(jobs) <= MAX_FILES - count, f"最多同时排队 {MAX_FILES} 份文件，请分批添加")
            for job in jobs:
                self.jobs[job.id] = job
            if not self.worker:
                self._start()
            self.wake.set()
            return [j.id for j in jobs]

    def _start(self):
        self.worker = threading.Thread(target=self._work, name="Keye imports", daemon=True)
        self.worker.start()

    def disable_processes(self):
        with self.lock:
            self.processes = False
            self.wake.set()

    def _failure(self, job, exc):
        with self.lock:
            if job.state in ("cancelled", "cancelling") or isinstance(exc, CancelledError):
                job.state, job.detail = "cancelled", "已取消"
            else:
                job.state, job.detail = "failed", str(exc)[:600] or "导入失败，请检查文件后重试"

    def _execute(self, job):
        try:
            job.check()
            result = self.run(job)
            with self.lock:
                job.check()
                job.result = result
                job.state, job.percent, job.detail = "done", 100, "已完成"
        except Exception as exc:
            self._failure(job, exc)
        finally:
            job.cleanup()

    def _choose(self, waiting, active):
        """Runs on the dispatcher only, never under the HTTP/UI lock."""
        first = waiting[0]
        if active and (not active[0].automatic or active[0].native_lane is None
                       or active[0].mode != first.mode or not self.processes):
            return None
        if first.source.suffix.lower() not in PRESENTATIONS or self.preferences is None:
            return None if active else (first, None, False)
        prefs = self.preferences()
        if prefs["pptMode"] != "auto" or prefs["pptEngine"] != "native":
            self.blocked_since = None
            return None if active else (first, prefs, False)

        prefix = []
        # Start the user's first file immediately. Inspect only a bounded
        # prefix while a previous file is already making progress.
        until = time.monotonic() + scheduling.PROBE_SECONDS
        for job in waiting[:scheduling.LOOKAHEAD if active else 1]:
            if job.mode != first.mode or job.source.suffix.lower() not in PRESENTATIONS:
                break
            if job.cost is None:
                job.family = scheduling.family(job.source)
                job.cost = scheduling.estimate(job.source, prefs["pptLocalVideo"] and not job.upload)
            prefix.append(job)
            if time.monotonic() >= until or self.closed:
                break
        costs = [j.cost for j in active]
        roots = {}
        for job in scheduling.candidates(prefix, active):
            # All candidates have the same operation. Avoid reopening the
            # settings database for every waiting file on a busy machine.
            if job.save_file not in roots:
                roots[job.save_file] = (self.spool, *(self.storage(job) if self.storage else ()))
            allowed, shortage = self.governor.admit(job.mode, job.cost, costs, roots[job.save_file])
            if len(active) >= self.governor.ceiling:
                return None
            if shortage:
                with self.lock:
                    if job.state == "queued":
                        job.detail = shortage + "，等待恢复…"
                        job.schedule = {"mode": "auto", "limit": 0, "reason": shortage}
                if self.blocked_since is None:
                    self.blocked_since = time.monotonic()
                elif time.monotonic() - self.blocked_since >= scheduling.PRESSURE_TIMEOUT:
                    raise ValueError(shortage + "后重试")
                return None
            if allowed:
                self.blocked_since = None
                for previous in prefix:
                    if previous is job:
                        break
                    previous.skips += 1
                return job, prefs, True
        return None

    def _work(self):
        owned = [NativeLane(self.spool) for _ in range(scheduling.MAX_LANES)]
        lanes = list(owned)
        active = {}
        try:
            with ThreadPoolExecutor(max_workers=len(lanes), thread_name_prefix="Keye import") as pool:
                while True:
                    self.wake.clear()
                    for job, (future, lane) in list(active.items()):
                        if future.done():
                            del active[job]
                            if lane:
                                lanes.append(lane)
                            future.result()
                    with self.lock:
                        waiting = [j for j in self.jobs.values() if j.state == "queued"]
                    if not active and not waiting:
                        return
                    if not waiting or len(active) == scheduling.MAX_LANES:
                        self.wake.wait(.4)
                        continue
                    try:
                        selected = self._choose(waiting, list(active))
                    except Exception as exc:
                        self._failure(waiting[0], exc)
                        waiting[0].cleanup()
                        continue
                    if not selected:
                        if self.governor.ceiling == 1 or not self.processes:
                            for lane in lanes:
                                lane.close()
                        self.wake.wait(.25)
                        continue
                    job, prefs, auto = selected
                    if not auto or self.governor.ceiling == 1 or not self.processes:
                        for lane in lanes:
                            lane.close()
                    with self.lock:
                        if job.state != "queued" or self.closed:
                            continue
                        job.state, job.detail = "running", "正在读取原文件"
                        job.preferences, job.automatic = prefs, auto
                        lane = None
                        if auto:
                            limit = self.governor.ceiling if self.processes else 1
                            reason = self.governor.reason if self.processes else "使用单进程"
                            job.schedule = {"mode": "auto", "limit": limit, "reason": reason}
                            # No extra interpreter for a single file or a small machine.
                            if self.processes and limit > 1 and (active or len(waiting) > 1 or lanes[-1].child):
                                lane = lanes.pop()
                                job.native_lane = lane
                        elif prefs:
                            job.schedule = {"mode": prefs["pptMode"], "limit": 1,
                                            "reason": "WPS 兼容" if prefs["pptEngine"] == "wps" else ""}
                        future = pool.submit(self._execute, job)
                        active[job] = future, lane
                        future.add_done_callback(lambda _: self.wake.set())
        finally:
            try:
                for lane in owned:
                    lane.close()
            finally:
                with self.lock:
                    self.worker = None
                    self.blocked_since = None
                    # A new request can arrive while the old processes are exiting.
                    if not self.closed and any(j.state == "queued" for j in self.jobs.values()):
                        self._start()

    def snapshot(self):
        with self.lock:
            return [job.snapshot() for job in self.jobs.values()]

    def change(self, action, ids):
        check(action in {"cancel", "clear"} and isinstance(ids, list)
              and all(isinstance(i, str) for i in ids), "无效的导入操作")
        with self.lock:
            self.wake.set()
            for key in ids:
                job = self.jobs.get(key)
                if not job:
                    continue
                if action == "cancel":
                    job.cancel()
                elif job.state not in ACTIVE:
                    if job.result and job.result.get("download"):
                        (self.spool / (job.id + ".htmlppt")).unlink(missing_ok=True)
                    del self.jobs[key]

    def close(self):
        with self.lock:
            self.closed = True
            self.wake.set()
            for job in self.jobs.values():
                job.cancel()
            worker = self.worker
        if worker:
            worker.join()

    def receive(self, stream, size, secret):
        """One JSON line followed by raw file slices, or desktop-authorized paths only."""
        line = stream.readline(min(size, 1024 * 1024))
        check(line.endswith(b"\n"), "缺少导入清单")
        manifest = json.loads(line)
        mode, files = manifest["mode"], manifest["files"]
        check(mode in {"open", "convert"} and isinstance(files, list)
              and 0 < len(files) <= MAX_FILES, f"每次请选择 1 至 {MAX_FILES} 份文件")
        jobs = []
        remaining = size - len(line)
        try:
            for info in files:
                name = info["name"]
                check(isinstance(name, str) and name and Path(name).name == name
                      and not reserved(name) and not any(c in name for c in '<>:"/\\|?*\0')
                      and Path(name).suffix.lower() in (PRESENTATIONS if mode == "convert" else DOCUMENTS),
                      "文件名或格式不受支持")
                if "path" in info:
                    path = info["path"]
                    check(secret and isinstance(path, str) and Path(path).is_absolute()
                          and Path(path).name == name and hmac.compare_digest(info["grant"], hmac.new(
                              secret.encode(), ("open-file\0" + path).encode(), hashlib.sha256).hexdigest()),
                          "文件未获得桌面打开授权")
                    jobs.append(ImportJob(self, Path(path), mode))
                else:
                    length = info["size"]
                    check(type(length) is int and 0 <= length <= min(remaining, MAX_SIZE), "文件过大或内容不完整")
                    upload = tempfile.TemporaryDirectory(dir=self.spool, ignore_cleanup_errors=True)
                    job = ImportJob(self, Path(upload.name) / name, mode, upload=upload,
                                    save_file=bool(secret and manifest.get("desktop") is True))
                    jobs.append(job)
                    remaining -= length
                    with job.source.open("xb") as target:
                        while length:
                            chunk = stream.read(min(length, 1024 * 1024))
                            check(chunk, "文件传输中断")
                            target.write(chunk)
                            length -= len(chunk)
            check(remaining == 0, "文件大小与导入清单不符")
            return self.submit(jobs)
        except BaseException:
            for job in jobs:
                job.cleanup()
            raise
