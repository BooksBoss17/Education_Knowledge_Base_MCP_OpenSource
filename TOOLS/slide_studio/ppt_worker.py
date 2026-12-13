"""Private native parsing processes for one desktop import queue.

No database access, final output path, unpickling, or input-driven command line.
Staged files live only for the lifetime of a single parent-owned conversion.
"""
from __future__ import annotations

from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

MAX_DOCUMENTS = 10
STALL_TIMEOUT = 120
REPLY_LIMIT = 32 * 1024
HERE = Path(__file__).resolve().parent


def _packet(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n"


def _send(**value):
    sys.stdout.buffer.write(_packet(value))
    sys.stdout.buffer.flush()


class _Progress:
    def __init__(self, folder, gate):
        self.flag = folder / "cancel.request"
        self.gate = gate
        self.last = time.monotonic()

    def check(self):
        if self.flag.exists():
            raise CancelledError()
        if time.monotonic() - self.last >= 5:
            _send(alive=True)
            self.last = time.monotonic()

    def __call__(self, progress, detail):
        self.check()
        _send(progress=progress, detail=detail)
        self.last = time.monotonic()

    @contextmanager
    def video_slot(self):
        # Cross-process lease. A dead process cannot leave a stale lock.
        if os.name != "nt":
            yield
            return
        import errno
        import msvcrt
        with self.gate.open("a+b") as f:
            f.seek(0)
            while True:
                self.check()
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    time.sleep(.1)
            try:
                yield
            finally:
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _prepare(request):
    from deck import asset_ids
    from ppt_native import Materials, assemble

    root = Path(request["scratch"])
    progress = _Progress(root, Path(request["gate"]))
    media_dir = Path(request["media"]) if request["media"] else None
    materials = Materials(root, progress, media_dir)
    doc = assemble(Path(request["source"]), request["title"], "serial", materials)
    metadata = {key: materials.files[key][0] for key in sorted(asset_ids(doc))}
    payload = json.dumps([doc, metadata], ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf8")
    progress.check()
    (root / "result.json").write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def serve():
    # The embedded interpreter deliberately omits the script directory.
    sys.path.insert(0, str(HERE))
    _send(ready=1)
    for _ in range(MAX_DOCUMENTS):
        data = sys.stdin.buffer.readline(1024 * 1024)
        if not data or not data.endswith(b"\n"):
            return
        try:
            _send(done=_prepare(json.loads(data)))
        except CancelledError:
            _send(cancelled=True)
            return
        except Exception as exc:
            _send(error=str(exc)[:600] or "无法读取此文稿")
            return


def _windows_job(process):
    """Attach a kill-on-close job before giving the child any document."""
    import ctypes as c
    from ctypes import wintypes as w

    class Basic(c.Structure):
        _fields_ = [("processTime", c.c_int64), ("jobTime", c.c_int64), ("flags", w.DWORD),
                    ("minimum", c.c_size_t), ("maximum", c.c_size_t), ("active", w.DWORD),
                    ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduler", w.DWORD)]

    class Extended(c.Structure):
        _fields_ = [("basic", Basic), ("io", c.c_uint64 * 6), ("memory", c.c_size_t * 4)]

    api = c.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.restype = w.HANDLE
    api.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
    api.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, w.LPVOID, w.DWORD]
    api.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    api.CloseHandle.argtypes = [w.HANDLE]
    handle = api.CreateJobObjectW(None, None)
    if not handle:
        raise c.WinError(c.get_last_error())
    try:
        info = Extended()
        info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (not api.SetInformationJobObject(handle, 9, c.byref(info), c.sizeof(info))
                or not api.AssignProcessToJobObject(handle, int(process._handle))):
            raise c.WinError(c.get_last_error())
    except BaseException:
        api.CloseHandle(handle)
        raise
    return lambda: api.CloseHandle(handle)


def _restore(materials, digest):
    from deck import asset_ids, check, validate
    from ppt_native import MAX_BYTES
    from store import ASSET_MIMES

    contents = (materials.root / "result.json").read_bytes()
    check(hashlib.sha256(contents).hexdigest() == digest, "转换结果不完整")
    document, files = json.loads(contents)
    validate(document)
    # validate() checks that all referenced names are 64 hexadecimal digits.
    check(set(files) == set(asset_ids(document)), "素材清单不完整")
    for key, mime in files.items():
        materials.check()
        path = materials.root / key
        check(mime in ASSET_MIMES and path.is_file() and not path.is_symlink(), "转换素材无效")
        size = path.stat().st_size
        materials.total += size
        check(0 < size <= MAX_BYTES and materials.total <= 1024 ** 3, "转换素材过大或为空")
        # The caller checks every SHA-256 at the actual point of use (store
        # insertion or streaming) before it is allowed to seal the import.
        materials.files[key] = mime, path
    return document


class NativeLane:
    """One caller at a time. The queue releases all lanes when it goes idle."""
    def __init__(self, spool):
        self.gate = spool / "video.lock"
        self.child = self.guard = self.io = None
        self.used = 0

    def close(self, *, abort=False):
        proc, self.child = self.child, None
        guard, self.guard = self.guard, None
        if proc is None:
            return
        try:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass
            if not abort:
                try:
                    proc.wait(timeout=.6)
                except subprocess.TimeoutExpired:
                    abort = True
            if abort and guard is None and proc.poll() is None:
                if os.name == "nt":
                    proc.kill()
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        finally:
            if guard:
                guard()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            if self.io:
                self.io.shutdown(wait=True, cancel_futures=True)
                self.io = None
            proc.stdout.close()

    def _start(self, job, root):
        self.used = 0
        self.child = subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", str(HERE / "ppt_worker.py")],
            cwd=HERE, executable=sys.executable, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt")
        if os.name == "nt":
            self.guard = _windows_job(self.child)
        self.io = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Keye native pipe")
        if self._read(job, root, timeout=12) != {"ready": 1}:
            raise ValueError("无法启动转换进程")

    def _read(self, job, root, timeout=STALL_TIMEOUT):
        future = self.io.submit(self.child.stdout.readline, REPLY_LIMIT)
        expiry = time.monotonic() + timeout
        while not future.done():
            try:
                job.check()
            except CancelledError:
                # Give the reader, decoders and video encoder a chance to
                # unwind. An unresponsive descendant is owned by our job.
                try:
                    (root / "cancel.request").touch()
                    future.result(timeout=1.5)
                except (OSError, ValueError, TimeoutError):
                    pass
                raise
            left = expiry - time.monotonic()
            if left <= 0:
                raise ValueError("转换进程长时间没有响应，请重试或选择串行处理")
            try:
                future.result(timeout=min(.075, left))
            except TimeoutError:
                pass
        job.check()
        line = future.result()
        if not line or not line.endswith(b"\n"):
            raise ValueError("转换进程已中断，请重试或选择串行处理")
        return json.loads(line)

    def prepare(self, source, title, materials):
        job, root = materials.progress, materials.root
        try:
            if self.child and (self.used >= MAX_DOCUMENTS or self.child.poll() is not None):
                self.close()
            if not self.child:
                try:
                    self._start(job, root)
                except (OSError, ValueError, subprocess.SubprocessError):
                    # No source has been handed off. Do not retry an interrupted
                    # or completed conversion in a second process.
                    self.close(abort=True)
                    job.check()
                    job.queue.disable_processes()
                    from ppt_native import assemble
                    return assemble(source, title, "serial", materials)
            job.check()
            self.child.stdin.write(_packet({
                "source": str(source), "title": title, "scratch": str(root), "gate": str(self.gate),
                "media": str(materials.media_dir) if materials.media_dir else None,
            }))
            self.child.stdin.flush()
            self.used += 1
            while True:
                reply = self._read(job, root)
                if "done" in reply:
                    return _restore(materials, reply["done"])
                if reply.get("cancelled"):
                    raise CancelledError()
                if "error" in reply:
                    raise ValueError(reply["error"])
                if "progress" in reply:
                    job(reply["progress"], reply["detail"])
                elif not reply.get("alive"):
                    raise ValueError("转换进程返回了无效进度")
        except BaseException:
            self.close(abort=True)
            raise


if __name__ == "__main__":
    serve()
