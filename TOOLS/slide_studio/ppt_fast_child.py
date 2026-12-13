"""Document-local, lazy subprocesses for image and legacy equation decoding."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time

HEAD = struct.Struct(">III")
LENGTH = struct.Struct(">I")
MAXIMUM = {"math": 8 * 1024**2, "image": 256 * 1024**2}
MAX_CALLS = 64
RECYCLE_BYTES = 128 * 1024**2


def serve(kind):
    if kind == "math":
        from legacy_math import convert

        def decode(payload, w, h):
            return convert(payload).encode("utf8")
    elif kind == "image":
        from ppt_native_images import _windows_png as decode
    else:
        raise ValueError("Unsupported decoder")
    source = sys.stdin.buffer
    target = sys.stdout.buffer
    target.write(b"KYD1")
    target.flush()
    for _ in range(MAX_CALLS):
        header = source.read(HEAD.size)
        if len(header) != HEAD.size:
            return
        size, w, h = HEAD.unpack(header)
        if not (0 < size <= MAXIMUM[kind] and w <= 3840 and h <= 3840):
            return
        raw = source.read(size)
        if len(raw) != size:
            return
        try:
            decoded = decode(raw, w, h)
            if len(decoded) > MAXIMUM[kind]:
                decoded = b""
        except Exception:
            decoded = b""
        target.write(LENGTH.pack(len(decoded)))
        target.write(decoded)
        target.flush()
        if not decoded:
            return
        del raw, decoded


class Decoder:
    """The pipe has a single owner, including in two-page manual mode."""
    def __init__(self, kind):
        self.kind = kind
        self.used = self.served = 0
        self.proc = self.thread = None
        self.lock = threading.Lock()

    def _start(self):
        self.proc = subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), self.kind],
            executable=sys.executable, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.used = self.served = 0
        if self.thread is None:
            self.thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="keye-io-" + self.kind)

    def _stop(self, kill=False):
        child, self.proc = self.proc, None
        if child is None:
            return
        if kill and child.poll() is None:
            child.kill()
        try:
            child.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            child.wait(timeout=.65)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        child.stdout.close()

    def close(self):
        with self.lock:
            self._stop()
            if self.thread is not None:
                self.thread.shutdown(wait=True, cancel_futures=True)
                self.thread = None

    def _exchange(self, child, raw, args):
        if not self.served and child.stdout.read(4) != b"KYD1":
            raise OSError("解码子进程未正常启动")
        w, h = map(int, args or (0, 0))
        child.stdin.write(HEAD.pack(len(raw), w, h))
        child.stdin.write(raw)
        child.stdin.flush()
        header = child.stdout.read(LENGTH.size)
        if len(header) != LENGTH.size:
            raise OSError("解码结果已中断")
        size, = LENGTH.unpack(header)
        if not 0 < size <= MAXIMUM[self.kind]:
            raise ValueError("无法解码嵌入对象")
        result = child.stdout.read(size)
        if len(result) != size:
            raise OSError("解码结果已截断")
        return result

    def apply(self, data, args, check, timeout=15):
        if not 0 < len(data) <= MAXIMUM[self.kind]:
            raise ValueError("嵌入对象大小超限")
        while not self.lock.acquire(timeout=.05):
            check()
        try:
            check()
            if self.proc is not None and (self.served >= MAX_CALLS or self.used >= RECYCLE_BYTES
                                          or self.proc.poll() is not None):
                self._stop()
            if self.proc is None:
                self._start()
            future = self.thread.submit(self._exchange, self.proc, data, args)
            until = time.monotonic() + timeout
            while not future.done():
                check()
                left = until - time.monotonic()
                if left <= 0:
                    raise subprocess.TimeoutExpired(self.kind, timeout)
                try:
                    future.result(min(.075, left))
                except TimeoutError:
                    continue
            out = future.result()
            self.served += 1
            self.used += len(data) + len(out)
            check()
            return out
        except BaseException:
            self._stop(True)
            raise
        finally:
            self.lock.release()


class Decoders:
    def __init__(self):
        self.math = Decoder("math")
        self.image = Decoder("image")
        self.check = lambda: None
        self._unavailable = set()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        try:
            self.math.close()
        finally:
            self.image.close()

    def request(self, module, args, data, timeout=15):
        from ppt_native_images import _child
        kind = {"legacy_math.py": "math", "ppt_native_images.py": "image"}[module]
        if kind not in self._unavailable:
            try:
                return getattr(self, kind).apply(data, args, self.check, timeout)
            except InterruptedError:
                raise
            except OSError:
                # A mixed installation may lack the worker. Retain the original
                # single-use subprocess, never retry cancellation or a timeout.
                self.check()
                self._unavailable.add(kind)
        return _child(module, args, data, timeout)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    serve(sys.argv[1])
