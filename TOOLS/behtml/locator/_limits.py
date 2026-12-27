"""Bound the actual parser even behind the Windows virtual-environment launcher."""
from contextlib import contextmanager
import os
import uuid

MEMORY = 1024**3


if os.name == "nt":
    import ctypes as c
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR

    _kernel = c.WinDLL("kernel32", use_last_error=True)
    _size = c.c_size_t

    class _Limits(c.Structure):
        _fields_ = [
            ("time", c.c_longlong * 2), ("flags", DWORD),
            ("working_set", _size * 2), ("processes", DWORD), ("affinity", _size),
            ("priority", DWORD), ("scheduling", DWORD),
            ("io", c.c_uint64 * 6), ("process_memory", _size), ("memory", _size),
            ("peaks", _size * 2),
        ]

    def _api(name, ret, *args):
        call = getattr(_kernel, name)
        call.restype = ret
        call.argtypes = args
        return call

    _new = _api("CreateJobObjectW", HANDLE, HANDLE, LPCWSTR)
    _open = _api("OpenJobObjectW", HANDLE, DWORD, BOOL, LPCWSTR)
    _set = _api("SetInformationJobObject", BOOL, HANDLE, DWORD, c.c_void_p, DWORD)
    _join = _api("AssignProcessToJobObject", BOOL, HANDLE, HANDLE)
    _self = _api("GetCurrentProcess", HANDLE)
    _close = _api("CloseHandle", BOOL, HANDLE)


@contextmanager
def owner():
    """The parent retains the only handle after the child joins, also on timeout."""
    if os.name != "nt":
        yield ""
        return
    name = "Local\\BeHtmlLocator-" + uuid.uuid4().hex
    c.set_last_error(0)
    job = _new(None, name)
    if not job:
        raise OSError()
    try:
        if c.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise OSError()
        limits = _Limits()
        limits.flags = 0x2000 | 0x200 | 8  # kill-on-close, Job memory, active processes
        limits.processes = 1
        limits.memory = MEMORY
        if not _set(job, 9, c.byref(limits), c.sizeof(limits)):
            raise OSError()
        yield name
    finally:
        _close(job)


def enter():
    """No document bytes or third-party imports before this succeeds."""
    if os.name != "nt":
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
        resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
        return
    handle = _open(1, False, os.environ.pop("BEHTML_LOCATOR_JOB"))  # JOB_OBJECT_ASSIGN_PROCESS
    if not handle:
        raise OSError()
    try:
        if not _join(handle, _self()):
            raise OSError()
    finally:
        _close(handle)
