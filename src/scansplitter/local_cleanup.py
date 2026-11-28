import os
import stat
from pathlib import Path


def _identity(info: os.stat_result) -> str:
    return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}"


def local_file_snapshot(root: Path, relative: Path, expected: str | None = None) -> str | None:
    import fcntl

    path = root / relative
    try:
        if path.resolve() != path:
            return None
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with open(path, "rb", opener=lambda name, _: os.open(name, flags)) as source:
            fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)
            opened = os.fstat(source.fileno())
            if not stat.S_ISREG(opened.st_mode):
                return None
            snapshot = _identity(opened)
            if expected is not None:
                if expected != snapshot or path.resolve() != path:
                    return None
                if _identity(path.stat(follow_symlinks=False)) != snapshot:
                    return None
                path.unlink()
            return snapshot
    except (OSError, RuntimeError):
        return None
