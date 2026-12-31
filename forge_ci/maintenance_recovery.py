"""Authenticated maintenance history for diagnostics only."""

import hashlib
import os
import sqlite3
import stat
from pathlib import Path

from forge_ci.publish import correction_fingerprints, git
from forge_release.evidence import fingerprint, record

_KIND = "maintenance-retained"
_ERRORS = (OSError, ValueError, TypeError, sqlite3.Error, OverflowError, RecursionError)


def _scope(root: Path) -> str:
    """Identify a local repository even without a configured upstream."""
    common = Path(os.fsdecode(git(root, "rev-parse", "--git-common-dir").rstrip(b"\n")))
    repository = (root / common).resolve(strict=True)
    info = repository.stat()
    return fingerprint(
        {
            "repository": str(repository),
            "device": info.st_dev,
            "inode": info.st_ino,
            "worktree": str(root.resolve()),
            "remotes": hashlib.sha256(git(root, "remote", "-v")).hexdigest(),
        }
    )


def _log_identity(name: str) -> list[int]:
    """Never follow a substituted link or advertise a replaced stage log."""
    info = Path(name).lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("Unsafe diagnostic log")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def retain(
    root: Path,
    head: tuple[bytes, bytes],
    initial: tuple[bytes, bytes] | None,
    expected: tuple[bytes, bytes],
    patch: bytes,
    result: int | None,
    log: str | None,
) -> bool:
    """Sign the checked candidate, never a later sample of arbitrary edits."""
    try:
        identity = None
        if log:
            try:
                identity = _log_identity(log)
            except (OSError, ValueError):
                log = None
        record(
            _KIND,
            _scope(root),
            {
                "revision": head[0].decode(),
                "branch": os.fsdecode(head[1]),
                "snapshot": correction_fingerprints(*expected),
                "correction": hashlib.sha256(patch).hexdigest(),
                "mixed": bool(initial and not initial[0].startswith(b"\0")),
                "result": result,
                "log": log,
                "log_identity": identity,
            },
        )
    except _ERRORS:
        return False
    return True
