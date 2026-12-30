"""Private staging and exclusive installation of verified release bytes."""

import ctypes
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.artifact_metadata import local_record
from forge_release.contracts import name


def trusted_directory(directory: Path) -> None:
    """Reject aliases and paths replaceable by another local user."""
    if directory.resolve(strict=True) != directory:
        raise ValueError("Unsafe materialization path")
    for part in (directory, *directory.parents):
        info = part.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid not in {0, os.geteuid()}
            or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)
        ):
            raise ValueError("Untrusted materialization parent")


@contextmanager
def staging(destination: Path | None) -> Iterator[Path | None]:
    """Keep incomplete downloads private and clean only our own staging tree."""
    if destination is None:
        yield None
        return
    target = destination.absolute()
    if ".." in target.parts or not target.name:
        raise ValueError("Invalid materialization path")
    trusted_directory(target.parent)
    if os.path.lexists(target):
        raise FileExistsError(target)
    stage = Path(tempfile.mkdtemp(dir=target.parent, prefix=".forge-assets-"))
    original = stage.lstat()
    try:
        yield stage
    finally:
        if os.path.lexists(stage) and os.path.samestat(original, stage.lstat()):
            shutil.rmtree(stage)


def verify_local(directory: Path, verified: Record) -> None:
    """Require exact local equality with a trusted verification receipt."""
    rows = [*verified["assets"], verified["checksums"], verified["provenance"]]
    expected = {name(row["file"], "verified asset") for row in rows}
    if (
        directory.is_symlink()
        or len({file.casefold() for file in expected}) != len(rows)
        or {p.name for p in directory.iterdir()} != expected
    ):
        raise ValueError("Unexpected local artifact inventory")
    for row in rows:
        actual = local_record(directory / row["file"], row.get("id", "metadata"))
        if actual["sha256"] != row["sha256"] or actual["size"] != row["size"]:
            raise ValueError("Local release asset mismatch")


def install(stage: Path, destination: Path, verified: Record) -> None:
    """Atomically expose the closed set without replacing even an empty directory."""
    target = destination.absolute()
    if stage.parent != target.parent:
        raise ValueError("Expected sibling staging directory")
    trusted_directory(stage.parent)
    verify_local(stage, verified)
    stage_fd = os.open(stage, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(stage_fd)
    finally:
        os.close(stage_fd)
    libc = ctypes.CDLL(None, use_errno=True)
    parent_fd = os.open(stage.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        source, dest = os.fsencode(stage.name), os.fsencode(target.name)
        if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
            result = libc.renameat2(parent_fd, source, parent_fd, dest, 1)
        elif sys.platform == "darwin" and hasattr(libc, "renameatx_np"):
            result = libc.renameatx_np(parent_fd, source, parent_fd, dest, 4)
        else:
            raise OSError("Exclusive directory rename unavailable")
        if result:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
