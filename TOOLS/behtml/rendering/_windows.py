"""Launch a process in a memory-bounded, kill-on-close Windows Job."""
import ctypes as c
from ctypes import wintypes as w
import subprocess
import time

P = c.c_void_p
SIZE = c.c_size_t
DWORD = w.DWORD
REF = c.byref
kernel = c.WinDLL("kernel32", use_last_error=True)


def api(lib, name, result, *parameters):
    func = getattr(lib, name)
    func.restype, func.argtypes = result, parameters
    return func


def checked(value):
    if not value:
        raise c.WinError(c.get_last_error())
    return value


class Startup(c.Structure):
    _fields_ = [
        ("size", DWORD), ("reserved", P), ("desktop", P), ("title", P),
        ("positions", DWORD * 7), ("flags", DWORD), ("show", w.WORD),
        ("count", w.WORD), ("reserved2", P), ("stdio", P * 3), ("attributes", P),
    ]


class ProcessInfo(c.Structure):
    _fields_ = [("process", P), ("thread", P), ("pid", DWORD), ("tid", DWORD)]


class JobLimits(c.Structure):
    _fields_ = [
        ("times", c.c_longlong * 2), ("flags", DWORD), ("min", SIZE),
        ("max", SIZE), ("active", DWORD), ("affinity", SIZE), ("priority", DWORD),
        ("scheduling", DWORD), ("counters", c.c_ulonglong * 6),
        ("process_memory", SIZE), ("job_memory", SIZE), ("peaks", SIZE * 2),
    ]


close = api(kernel, "CloseHandle", w.BOOL, P)
new_job = api(kernel, "CreateJobObjectW", P, P, P)
set_job = api(kernel, "SetInformationJobObject", w.BOOL, P, c.c_int, P, DWORD)
query_job = api(kernel, "QueryInformationJobObject", w.BOOL, P, c.c_int, P, DWORD, P)
init_list = api(kernel, "InitializeProcThreadAttributeList", w.BOOL, P, DWORD, DWORD, P)
set_attribute = api(kernel, "UpdateProcThreadAttribute", w.BOOL, P, DWORD, SIZE, P, SIZE, P, P)
del_list = api(kernel, "DeleteProcThreadAttributeList", None, P)
create = api(kernel, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, P, P, w.BOOL,
             DWORD, P, w.LPCWSTR, P, P)
resume = api(kernel, "ResumeThread", DWORD, P)
wait = api(kernel, "WaitForSingleObject", DWORD, P, DWORD)
exit_code = api(kernel, "GetExitCodeProcess", w.BOOL, P, P)
stop = api(kernel, "TerminateJobObject", w.BOOL, P, DWORD)


def _launch(job, args, cwd, env):
    size, pi, si = SIZE(), ProcessInfo(), Startup()
    count = 1
    init_list(None, count, 0, REF(size))
    attrs = c.create_string_buffer(size.value)
    checked(init_list(attrs, count, 0, REF(size)))
    try:
        # Assign the Job at creation to avoid orphaning a child on supervisor exit.
        child_job = P(job)
        checked(set_attribute(attrs, 0, 0x2000D, REF(child_job), c.sizeof(child_job), None, None))
        si.size, si.flags, si.attributes = c.sizeof(si), 1, c.addressof(attrs)
        line = c.create_unicode_buffer(subprocess.list2cmdline(args))
        block = c.create_unicode_buffer("\0".join(f"{k}={v}" for k, v in sorted(env.items())) + "\0")
        # CREATE_NO_WINDOW, EXTENDED_STARTUPINFO_PRESENT, UNICODE_ENVIRONMENT, SUSPENDED
        checked(create(str(args[0]), line, None, None, False, 0x08080404, block,
                       str(cwd), REF(si), REF(pi)))
        return pi
    finally:
        del_list(attrs)


def run(args, cwd, env, deadline, *, max_processes=3, monitor=None, budget=2):
    job = checked(new_job(None, None))
    pi = None
    try:
        limits = JobLimits()
        limits.flags = 0x2000 | 0x200 | 8  # Kill on close, aggregate commit, active process limit
        limits.active = max_processes
        if budget not in (2, 6):raise ValueError("Unexpected job budget")
        limits.job_memory = budget * 1024**3
        checked(set_job(job, 9, REF(limits), c.sizeof(limits)))
        pi = _launch(job, args, cwd, env)
        if resume(pi.thread) == 0xFFFFFFFF:
            raise c.WinError(c.get_last_error())
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            rc = wait(pi.process, min(250, int(remaining * 1000)))
            if rc == 0:
                break
            if rc != 258:
                raise c.WinError(c.get_last_error())
            if monitor:
                monitor()
        code = DWORD()
        checked(exit_code(pi.process, REF(code)))
        checked(query_job(job, 9, REF(limits), c.sizeof(limits), None))
        return code.value, limits.peaks[1]
    finally:
        if pi:
            stop(job, 1)
            wait(pi.process, 2000)
            close(pi.thread)
            close(pi.process)
        close(job)
