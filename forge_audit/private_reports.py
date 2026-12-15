"""Store audit findings outside public workflow artifacts."""

import ctypes
import errno
import os
import re
import stat
import tempfile
import time
from pathlib import Path

from forge_audit.authorization import AuditRequest


def publish_report(temporary: Path, destination: Path) -> None:
    """Atomically publish a completed report without replacing a receipt."""
    link = getattr(os, "link", None)
    if link is not None:
        try:
            link(temporary, destination)
        except OSError as exc:
            if exc.errno not in {
                errno.ENOSYS,
                errno.ENOTSUP,
                errno.EOPNOTSUPP,
            }:
                raise
        else:
            return

    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise OSError(
            errno.ENOTSUP,
            "Atomic no-replace report publication is unavailable",
        )

    rename.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    rename.restype = ctypes.c_int

    at_fdcwd = -100
    rename_noreplace = 1

    if (
        rename(
            at_fdcwd,
            os.fsencode(temporary),
            at_fdcwd,
            os.fsencode(destination),
            rename_noreplace,
        )
        != 0
    ):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))


def retain(root: Path, request: AuditRequest, correlation: str, report: str) -> None:
    """Write a private report without replacing an existing receipt."""
    if not re.fullmatch(r"[0-9a-f-]{36}", correlation):
        raise ValueError("Invalid correlation")
    if request.installation_id <= 0 or request.repository_id <= 0:
        raise ValueError("Invalid tenant")
    directory = root
    for component in ("", str(request.installation_id), str(request.repository_id)):
        directory = directory / component
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("Unsafe report directory")
    path = directory / f"{correlation}.json"
    with tempfile.NamedTemporaryFile(
        dir=directory, mode="w", encoding="utf-8", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(report)
            stream.flush()
            os.fsync(stream.fileno())
            publish_report(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def expire(directory: Path, days: int) -> int:
    """Remove expired regular report files from a trusted tenant directory."""
    if days < 1:
        raise ValueError("Retention must be positive")
    info = directory.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("Unsafe report directory")
    cutoff = time.time() - days * 86400
    removed = 0
    for path in directory.iterdir():
        info = path.lstat()
        if (
            re.fullmatch(r"[0-9a-f-]{36}\.json", path.name)
            and stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_mtime < cutoff
        ):
            path.unlink()
            removed += 1
    return removed
