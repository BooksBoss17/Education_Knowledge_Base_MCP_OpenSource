"""Admission for mixed local work on an interactive Windows host.

Keep hardware polling outside the manager loop: a stalled display driver must
not stall the CPU queue, status IPC, or process-exit checks.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time

from .common import fingerprint

GIB = 1024 ** 3
MIB = 1024 ** 2
FRESH_SECONDS = 5


class _Memory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
        (name, ctypes.c_uint64) for name in (
            "total", "available", "total_pagefile", "available_pagefile",
            "total_virtual", "available_virtual", "extended")]


class _Perf(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint32)] + [(name, ctypes.c_size_t) for name in (
        "commit_total", "commit_limit", "commit_peak", "physical_total", "physical_available",
        "system_cache", "kernel_total", "kernel_paged", "kernel_nonpaged", "page_size")] + [
        (name, ctypes.c_uint32) for name in ("handles", "processes", "threads")]


class HostSampler:
    def __init__(self):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.psapi = ctypes.WinDLL("psapi", use_last_error=True)
        self.previous = None

    def sample(self):
        memory = _Memory()
        memory.length = ctypes.sizeof(memory)
        perf = _Perf()
        perf.cb = ctypes.sizeof(perf)
        idle, system, user = (ctypes.c_uint64() for _ in range(3))
        if not self.kernel.GlobalMemoryStatusEx(ctypes.byref(memory)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not self.psapi.GetPerformanceInfo(ctypes.byref(perf), perf.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        if not self.kernel.GetSystemTimes(*(ctypes.byref(v) for v in (idle, system, user))):
            raise ctypes.WinError(ctypes.get_last_error())
        total = system.value + user.value
        now = time.monotonic()
        busy = None
        if self.previous:
            before, idle_before, tm = self.previous
            if 0 < now - tm <= FRESH_SECONDS and total > before:
                busy = max(0.0, min(100.0, 100 * (1 - (idle.value - idle_before) / (total - before))))
        self.previous = total, idle.value, now
        return {"total_physical_bytes": int(memory.total), "physical_free_bytes": int(memory.available),
                "commit_headroom_bytes": (perf.commit_limit - perf.commit_total) * perf.page_size,
                "commit_limit_bytes": perf.commit_limit * perf.page_size,
                "cpu_logical": (getattr(os, "process_cpu_count", os.cpu_count)() or 1),
                "cpu_busy_pct": busy, "sample_epoch": time.time()}


def memory_floors(host):
    total = host["total_physical_bytes"]
    reserve = min(4 * GIB, max(512 * MIB, total // 8))
    commit = min(4 * GIB, max(512 * MIB, host["commit_limit_bytes"] // 12))
    return reserve, commit


def capacity(host, gpu, active):
    """Compute a total concurrency ceiling and residual host reservations."""
    result = {"schema": "ekb-adaptive-capacity-v1", "observed_epoch": host.get("sample_epoch"),
              "active_workers": len(active), "gpu_uuid": gpu.get("gpu_uuid"),
              "gpu_total_bytes": gpu.get("gpu_total_bytes"), "gpu_free_bytes": gpu.get("gpu_free_bytes"),
              "gpu_mapping_supported": bool(gpu.get("mapping_supported")),
              "cpu_logical": host.get("cpu_logical"), "cpu_busy_pct": host.get("cpu_busy_pct"),
              "total_physical_bytes": host.get("total_physical_bytes"),
              "physical_free_bytes": host.get("physical_free_bytes"),
              "commit_headroom_bytes": host.get("commit_headroom_bytes"), "reasons": [],
              "local_worker_limit": 0, "suggested_agent_limit": 0}
    if not host or host["cpu_busy_pct"] is None:
        result["reasons"].append("HOST_SAMPLE_NOT_READY")
        return result
    physical_floor, commit_floor = memory_floors(host)
    physical_remaining = host["physical_free_bytes"] - physical_floor
    commit_remaining = host["commit_headroom_bytes"] - commit_floor
    for job in active:
        req = job["requirement"]
        # owned_memory excludes the controller; shared working pages can make
        # RSS > private. Only credit the smaller value toward physical use.
        usage = job.get("latest_observation", {})
        private = usage.get("owned_private_bytes", 0)
        resident = min(private, usage.get("owned_working_bytes", 0))
        physical_remaining -= max(0, req["extra_physical_bytes"] - resident)
        commit_remaining -= max(0, req["extra_private_bytes"] - private)
    result.update(available_physical_budget_bytes=physical_remaining,
                  available_commit_budget_bytes=commit_remaining)
    cores = host["cpu_logical"]
    cpu_limit = min(4, max(1, cores // 2))
    if host["cpu_busy_pct"] >= 85 or host.get("pressure_hold"):
        result["reasons"].append("CPU_PRESSURE")
    if min(physical_remaining, commit_remaining) <= 0:
        result["reasons"].append("HOST_MEMORY_PRESSURE")
    if result["reasons"]:
        return result
    if host["cpu_busy_pct"] >= 70:
        cpu_limit = 1
    result["local_worker_limit"] = cpu_limit
    # Agents execute in the host, but their local read/render calls cost memory.
    # Model this as a total limit; local jobs still pass their own admission.
    result["suggested_agent_limit"] = min(3, cpu_limit, max(1, min(physical_remaining, commit_remaining) // (512*MIB)))
    return result


def decide(job, active, cap, gpu, programs=None):
    """Classify one ready job against this sample. Caller launches at most one per tick."""
    kind = job.get("resource_kind")
    program = (programs or {}).get(job.get("program_id"), {})
    if programs:
        slot = program.get("exclusive_slot")
        if slot and any(programs.get(other.get("program_id"), {}).get("exclusive_slot")==slot for other in active):
            return "WAIT", "REGISTERED_MODEL_SLOT_IN_USE"
    req = job["requirement"]
    gpu_demand = req["extra_gpu_mib"] * MIB
    if kind == "cpu" and gpu_demand:
        return "CAPACITY_INSUFFICIENT", "CPU_RESOURCE_PROFILE_REQUESTS_GPU"
    if cap["reasons"]:
        return "WAIT", cap["reasons"][0]
    if kind != "cpu":
        if not gpu:
            return "WAIT", "GPU_OBSERVATION_UNAVAILABLE"
        if (not gpu.get("mapping_supported") or gpu.get("gpu_count") != 1 or
                job.get("gpu_key", "GPU:0") not in ("GPU:0", gpu["gpu_uuid"])):
            return "CAPACITY_INSUFFICIENT", "GPU_MAPPING_UNCONFIRMED"
        if any(other.get("resource_kind") != "cpu" for other in active):
            return "WAIT", "GPU_IN_USE_OR_EXIT_PENDING"
        # A model's measured peak request and its pre-load free-memory floor
        # serve different purposes. Honor both before creating its process.
        preload_gpu = program.get("preload_gpu_mib", 0) * MIB
        preload_ram = program.get("preload_ram_mib", 0) * MIB
        if preload_gpu > gpu["gpu_total_bytes"] or (preload_ram and preload_ram > cap["total_physical_bytes"]):
            return "CAPACITY_INSUFFICIENT", "MODEL_PRELOAD_EXCEEDS_DEVICE"
        if preload_gpu > gpu["gpu_free_bytes"] or (preload_ram and preload_ram > cap["physical_free_bytes"]):
            return "WAIT", "MODEL_PRELOAD_HEADROOM"
        reserve = max(512*MIB, min(3*GIB, gpu["gpu_total_bytes"] // 6))
        if gpu_demand + reserve > gpu["gpu_total_bytes"]:
            return "CAPACITY_INSUFFICIENT", "INSUFFICIENT_DEVICE_VRAM"
        if gpu_demand + reserve > gpu["gpu_free_bytes"]:
            return "WAIT", "DESKTOP_VRAM_RESERVE"
    if active and (kind not in ("cpu","gpu") or any(other.get("resource_kind") not in ("cpu","gpu") for other in active)):
        return "WAIT", "UNKNOWN_EXCLUSIVE_PROFILE"
    if len(active) >= cap["local_worker_limit"]:
        return "WAIT", "LOCAL_WORKER_LIMIT"
    if req["extra_physical_bytes"] > cap["available_physical_budget_bytes"]:
        return "WAIT", "PHYSICAL_MEMORY_RESERVED"
    if req["extra_private_bytes"] > cap["available_commit_budget_bytes"]:
        return "WAIT", "COMMIT_RESERVED"
    return "ADMIT", "RESOURCES_AVAILABLE"


class AdaptiveDispatch:
    def __init__(self, manager, policy_identity):
        self.manager = manager
        self.policy_identity = policy_identity
        self.lock = threading.Lock()
        self.readings = {}
        self.host = HostSampler()
        for name, fn in (("host", self.host.sample), ("gpu", manager.adapter.sample)):
            threading.Thread(target=self.poll, args=(name,fn), daemon=True,
                             name=f"dispatch-sampler-{name}").start()

    def poll(self, name, fn):
        stop = self.manager.stop
        cooldown_until = 0
        while not stop.is_set():
            started = time.monotonic()
            try:
                sample = fn()
                finished = time.monotonic()
                sampled = sample.get("sample_epoch", time.time())
                if finished-started > FRESH_SECONDS or abs(time.time()-sampled) > FRESH_SECONDS:
                    cooldown_until = finished + FRESH_SECONDS
                if name == "host" and sample["cpu_busy_pct"] is not None and sample["cpu_busy_pct"] >= 85:
                    cooldown_until = finished + 2
                if name == "host" and finished < cooldown_until:
                    sample["pressure_hold"] = True
                if name == "gpu" and finished < cooldown_until:
                    sample = {}
            except Exception:
                sample = {}
            with self.lock:
                self.readings[name] = (started, sample)
            if stop.wait(.75):
                return

    def snapshots(self):
        with self.lock:
            now = time.monotonic()
            result = []
            for name in ("host", "gpu"):
                stamp, sample = self.readings.get(name, (0, {}))
                result.append(dict(sample) if now-stamp <= FRESH_SECONDS else {})
            return tuple(result)

    def active(self):
        with self.manager.active_lock:
            identifiers = set(self.manager.active)
            markers = tuple(self.manager.orphan_records)
        active = [self.manager.store.status(key) for key in identifiers]
        for marker in markers:
            if marker.stem not in identifiers:
                # A surviving named Job still consumes its reservation. Its old
                # process-tree memory counter cannot be credited after restart.
                try:
                    orphan = self.manager.store.status(marker.stem)
                except Exception:
                    orphan = {"resource_kind":"unknown", "requirement":{
                        "extra_private_bytes":0,"extra_physical_bytes":0,"extra_gpu_mib":0}}
                active.append({**orphan, "latest_observation":{}})
        return active

    def capacity(self):
        host, gpu = self.snapshots()
        return capacity(host, gpu, self.active())

    def observation(self, kind):
        host, gpu = self.snapshots()
        if not host or (kind != "cpu" and not gpu):
            return None
        return {**(gpu if kind != "cpu" else {}), **host}

    def policy(self, kind, observed):
        if kind != "cpu":
            return self.manager.adapter.policy(observed)
        result = {"schema":"ekb-cpu-worker-policy-v1", "total_physical_bytes":observed["total_physical_bytes"]}
        return {**result, "policy_fingerprint":fingerprint(result)}

    def schedule(self):
        manager = self.manager
        manager.store.expire_waiting(time.time())
        queued = manager.store.list(("QUEUED", "WAITING_RESOURCES"), limit=1000)
        if not queued:
            return
        host, gpu = self.snapshots()
        active = self.active()
        cap = capacity(host, gpu, active)
        for job in queued:
            kind = job.get("resource_kind")
            decision, reason = decide(job, active, cap, gpu, manager.registry["programs"])
            detected = {"decision":decision,"reasons":[reason]}
            if decision == "ADMIT":
                observed = {**(gpu if kind != "cpu" else {}), **host}
                try:
                    policy = self.policy(kind, observed)
                    if job.get("policy") and self.policy_identity(policy) != self.policy_identity(job["policy"]):
                        detected = {"decision":"CAPACITY_INSUFFICIENT","reasons":["DEVICE_POLICY_CHANGED_AFTER_REGISTRATION"]}
                    elif kind != "cpu":
                        observed["group_current_bytes"] = sum(j.get("latest_observation",{}).get("owned_private_bytes",0) for j in active)
                        detected = manager.adapter.admit(policy, observed, job["requirement"])
                except Exception as exc:
                    detected = {"decision":"WAIT","reasons":["DEVICE_OBSERVATION_INVALID"],"message":str(exc)}
            if detected["decision"] == "ADMIT":
                admission = {**detected,"adaptive":cap}
                starting = manager.store.transition(job["job_id"],"STARTING",updates={
                    "policy":policy,"execution_fingerprint":fingerprint({"registration":job["dedupe_fingerprint"],"policy":policy}),
                    "admission":admission},expected=("QUEUED","WAITING_RESOURCES"))
                if starting["state"]=="STARTING":
                    manager.launch(starting)
                    return
                continue
            state = "CAPACITY_INSUFFICIENT" if detected["decision"] == "CAPACITY_INSUFFICIENT" else "WAITING_RESOURCES"
            error = {"code":detected["reasons"][0],"details":detected}
            if job["state"] != state or (job.get("error") or {}).get("code") != error["code"]:
                manager.store.transition(job["job_id"],state,error=error,expected=("QUEUED","WAITING_RESOURCES"))

