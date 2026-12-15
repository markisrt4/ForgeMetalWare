"""Read tracked files without following replaceable directory links."""

import os
import stat
from pathlib import Path

LIMIT = 8 * 1024 * 1024


def read_tracked(root: Path, name: bytes) -> bytes:
    """Walk repository components using pinned directory descriptors."""
    parts = name.split(b"/")
    if any(part in (b"", b".", b"..") for part in parts):
        raise ValueError("Invalid tracked path")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    directory = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
                raise ValueError("Unsupported file")
            data = stream.read(LIMIT + 1)
            if (
                len(data) != info.st_size
                or os.fstat(fd).st_mtime_ns != info.st_mtime_ns
            ):
                raise ValueError("File changed during scan")
            return data
    finally:
        os.close(directory)
