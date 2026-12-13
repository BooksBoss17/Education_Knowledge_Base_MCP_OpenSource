"""Admission control for automatic native imports. No persistent machine profile."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import time
import zipfile

MIB = 1024 ** 2
GIB = 1024 ** 3
MAX_LANES = 4
LOOKAHEAD = 32
PROBE_SECONDS = .04
MAX_SKIPS = 5
PRESSURE_TIMEOUT = 30
SAMPLE_INTERVAL = .4


@dataclass(frozen=True)
class Cost:
    size: int = 0
    media: int = 0
    largest: int = 0
    objects: int = 0
    clips: int = 0
    legacy: int = 0
    binary: bool = False

    @property
    def priority(self):
        work = max(self.media, self.size) + (2 * self.objects + 12 * self.clips) * MIB
        return self.legacy, work

    @property
    def memory(self):
        # Soft estimates, not promises about peak allocation. The binary reader
        # can retain both the file and the OLE stream, unlike the ZIP reader.
        chunk = max(self.largest, self.size if self.binary else 0)
        base = 384 + (480 if self.legacy else 160 if self.clips else 0)
        return base * MIB + 3 * min(chunk, 512 * MIB) + min(192, self.objects * 2) * MIB

    @property
    def space(self):
        # Includes source copy, extracted media, output, SQLite and its journal.
        return 96 * MIB + self.size + min(max(self.size, self.media), GIB) * 4


class _DirectoryProbe:
    """Bound reads before ZipFile even allocates the central directory."""
    def __init__(self, file):
        self.file = file
        self.seek, self.tell, self.seekable = file.seek, file.tell, file.seekable
        self.budget = 6 * MIB

    def read(self, n=-1):
        if n < 0:
            n = min(self.budget + 1, 65558)
        if n > self.budget or n > 2 * MIB:
            raise ValueError("directory probe limit")
        data = self.file.read(n)
        self.budget -= len(data)
        return data


def estimate(path, local_video=False):
    """Ranking hints only. No linked file/URL access or extraction of payloads."""
    size = 0
    try:
        size = path.stat().st_size
        with path.open("rb") as raw:
            if raw.read(4) != b"PK\x03\x04":
                return Cost(size, binary=True)
            with zipfile.ZipFile(_DirectoryProbe(raw)) as archive:
                if len(archive.filelist) > 24000:
                    return Cost(size, binary=True)
                media = largest = objects = clips = legacy = 0
                remaining = 768 * 1024
                for item in archive.filelist:
                    name = item.filename.lower()
                    if name.startswith(("ppt/media/", "ppt/embeddings/", "ppt/fonts/")):
                        media += item.file_size
                        largest = max(largest, item.file_size)
                        objects += name.endswith((".wmf", ".emf", ".tif", ".tiff", ".bmp", ".bin", ".fntdata"))
                        legacy += name.endswith((".wmv", ".avi"))
                        clips += name.endswith((".mp4", ".m4v"))
                    elif (local_video and name.startswith("ppt/slides/_rels/") and name.endswith(".rels")
                          and 0 < item.file_size <= min(remaining, 65536) and item.compress_size <= 65536
                          and item.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)):
                        remaining -= item.file_size
                        data = archive.read(item).lower()
                        legacy += len(re.findall(br"""\.(?:wmv|avi)["']""", data))
                        clips += len(re.findall(br"""\.(?:mp4|m4v)["']""", data))
                return Cost(size, media, largest, objects, clips, legacy)
    except Exception:
        # The real converter reports unsupported, missing or damaged documents.
        return Cost(size, binary=True)


def family(source):
    # Reserve all suffixes the no-overwrite allocator could choose. Keep order
    # even for "Report", "report (2)" and duplicates from different folders.
    from portable import filename
    name = filename(source.stem, "").casefold()
    return re.sub(r"(?: \([0-9]+\))+$", "", name)


@dataclass(frozen=True)
class Pressure:
    processors: int = 1
    busy: float | None = None
    available: int | None = None
    commit: int | None = None
    limited: bool = False
    disk: int | None = None


class _Memory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("used", ctypes.c_uint32)] + [
        (key, ctypes.c_uint64) for key in ("total", "free", "limit", "commit", "va", "va_free", "extended")]


class _Power(ctypes.Structure):
    _fields_ = [(key, ctypes.c_ubyte) for key in ("ac", "battery", "pct", "saver")] + [
        ("remaining", ctypes.c_uint32), ("full", ctypes.c_uint32)]


class Meter:
    def __init__(self):
        self.ticks = None
        self.at = None
        self.last = Pressure()
        self.roots = ()
        if os.name == "nt":
            self._cpu(ctypes.windll.kernel32)

    def _cpu(self, kernel):
        idle, system, user = (ctypes.c_uint64() for _ in range(3))
        if not kernel.GetSystemTimes(ctypes.byref(idle), ctypes.byref(system), ctypes.byref(user)):
            return None
        old, self.ticks = self.ticks, (idle.value, system.value + user.value)
        if old and self.ticks[1] > old[1]:
            return min(1., max(0., 1 - (self.ticks[0] - old[0]) / (self.ticks[1] - old[1])))
        return None

    def sample(self, now, roots):
        if self.at is not None and now - self.at < SAMPLE_INTERVAL and self.roots == roots:
            return self.last
        free = []
        for root in roots:
            if str(root).startswith("\\\\"):
                continue
            try:
                path = Path(root)
                free.append(shutil.disk_usage(path if path.exists() else path.parent).free)
            except OSError:
                pass
        disk = min(free, default=None)
        reading = Pressure(disk=disk)
        if os.name == "nt":
            try:
                kernel = ctypes.windll.kernel32
                cpu = self._cpu(kernel)
                cores = getattr(os, "process_cpu_count", os.cpu_count)() or 1
                m = _Memory(length=ctypes.sizeof(_Memory))
                p = _Power()
                if kernel.GlobalMemoryStatusEx(ctypes.byref(m)):
                    limited = (not kernel.GetSystemPowerStatus(ctypes.byref(p)) or p.ac == 0 or p.saver == 1)
                    reading = Pressure(cores, cpu, m.free, m.commit, limited, disk)
            except (AttributeError, OSError):
                pass
        self.at, self.roots, self.last = now, roots, reading
        return reading


class Governor:
    """A drop applies to the next admission. Recovery needs sustained headroom."""
    def __init__(self, meter=None, clock=time.monotonic):
        self.meter = meter or Meter()
        self.clock = clock
        self.good_since = None
        self.recover = 0.
        self.ceiling = 1
        self.reason = ""

    def capacity(self, metrics, mode, now):
        p = metrics
        if (p.busy is None or p.available is None or p.commit is None or p.disk is None):
            reason = "性能信息不完整"
        elif p.limited:
            reason = "电池供电或节能"
        elif p.processors < 4:
            reason = "处理器资源有限"
        elif p.busy >= .85:
            reason = "处理器繁忙"
        elif min(p.available, p.commit) < 3 * GIB or p.disk < 2 * GIB:
            reason = "可用空间有限"
        else:
            reason = ""
        if reason:
            self.good_since = None
            self.recover = now + 1.2
            return 1, reason
        if now < self.recover:
            return 1, "等待负载稳定"
        # Editing writes to a common SQLite database. Only independent file
        # exports can use more than two processes. Keep room for the editor.
        if (mode != "convert" or p.processors < 8 or p.busy > .60
                or min(p.available, p.commit, p.disk) < 8 * GIB):
            self.good_since = None
            return 2, ""
        if self.good_since is None:
            self.good_since = now
        steady = now - self.good_since
        if steady >= 2.4 and p.processors >= 12 and p.busy <= .45 and min(p.available, p.commit) >= 12 * GIB:
            return MAX_LANES, ""
        return (3 if steady >= 1.2 else 2), ""

    def admit(self, mode, cost, active, roots):
        now = self.clock()
        p = self.meter.sample(now, roots)
        cap, reason = self.capacity(p, mode, now)
        self.ceiling, self.reason = cap, reason
        if len(active) >= cap:
            return False, ""
        memory = sum(c.memory for c in active) + cost.memory
        space = sum(c.space for c in active) + cost.space
        # A single item can still run on a small PC. Only severe shortfalls
        # hold the first job, never a diagnostic failure or a high CPU reading.
        if active:
            if min(p.available, p.commit) < memory + 1536 * MIB or p.disk < space + 512 * MIB:
                self.reason = "为在途文稿预留空间"
                return False, ""
        else:
            if p.disk is not None and p.disk < min(cost.space, 128 * MIB + cost.size):
                return False, "磁盘空间不足，请清理临时目录或转换文件夹所在磁盘"
            if ((p.available is not None and p.available < 320 * MIB)
                    or (p.commit is not None and p.commit < min(cost.memory, GIB))):
                return False, "可用内存不足，请关闭其他应用"
        return True, ""


def candidates(waiting, active):
    """Rank a bounded prefix. A skipped head eventually runs before new arrivals."""
    occupied = {j.family for j in active}
    legacy_busy = any(j.cost.legacy for j in active)
    eligible = []
    for job in waiting:
        if job.family not in occupied and not (legacy_busy and job.cost.legacy):
            eligible.append(job)
        occupied.add(job.family)
        if job.skips >= MAX_SKIPS:
            # A conflicting name may be blocked by a writer. Prioritize the
            # first outstanding family without letting new arrivals overtake it.
            return eligible[-1:] if eligible and eligible[-1] is job else eligible[:1]
    # For the very first admission keep the visible first file responsive.
    if not active or len(eligible) < 2:
        return eligible[:1]
    return sorted(eligible, key=lambda j: j.cost.priority, reverse=True)
