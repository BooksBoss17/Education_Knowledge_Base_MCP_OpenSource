"""Local fixed-volume guards used on both sides of the process boundary."""
import os
from pathlib import Path
import stat

_MAX_BYTES = 1024**3


def source_identity(source):
    file = Path(source)
    if ".." in file.parts or str(file).startswith(("\\\\", "//")):
        raise ValueError()
    if os.name == "nt" and file.drive and not file.is_absolute():
        raise ValueError()
    file = file.absolute()
    if os.name == "nt":
        import ctypes
        if (len(file.drive) != 2 or file.drive[-1] != ":" or file.is_reserved()
                or any(":" in p or p != p.rstrip(" .") for p in file.parts[1:])
                or ctypes.windll.kernel32.GetDriveTypeW(file.anchor) != 3):
            raise ValueError()
    for part in reversed([file, *file.parents]):
        st = part.lstat()
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 1024:
            raise ValueError()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not 0 < st.st_size <= _MAX_BYTES:
        raise ValueError()
    return file, (st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns)
