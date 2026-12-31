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


def termux_boundary(directory: Path) -> frozenset[Path]:
    """Recognize the private Termux application filesystem hierarchy."""
    app = Path("/data/data/com.termux")
    files = app / "files"
    prefix = files / "usr"
    uid = os.geteuid()

    if (
        sys.platform != "android"
        or uid < 10000
        or Path(sys.base_prefix) != prefix
        or not directory.is_relative_to(files)
    ):
        return frozenset()

    try:
        root = app.lstat()
        storage = files.lstat()
        runtime = prefix.lstat()
        if (
            app.resolve(strict=True) != app
            or prefix.resolve(strict=True) != prefix
            or not stat.S_ISDIR(root.st_mode)
            or root.st_uid != uid
            or stat.S_IMODE(root.st_mode) != 0o700
            or not stat.S_ISDIR(storage.st_mode)
            or storage.st_uid != uid
            or storage.st_gid != uid
            or stat.S_IMODE(storage.st_mode) != 0o771
            or not stat.S_ISDIR(runtime.st_mode)
            or runtime.st_uid != uid
            or stat.S_IMODE(runtime.st_mode) != 0o700
        ):
            return frozenset()

        ancestors = (Path("/data"), Path("/data/data"))
        for ancestor in ancestors:
            info = ancestor.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != 1000
                or info.st_gid != 1000
                or stat.S_IMODE(info.st_mode) != 0o771
                or os.access(ancestor, os.W_OK)
            ):
                return frozenset()

        return frozenset((*ancestors, files))
    except OSError:
        return frozenset()


def trusted_directory(directory: Path) -> None:
    """Reject aliases and paths replaceable by another local user."""
    if directory.resolve(strict=True) != directory:
        raise ValueError("Unsafe materialization path")
    boundary = termux_boundary(directory)
    for part in (directory, *directory.parents):
        if part in boundary:
            continue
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
        rename = getattr(libc, "renameat2", None)
        if rename is not None:
            flags = 1
        else:
            rename = getattr(libc, "renameatx_np", None)
            flags = 4
        if rename is None:
            raise OSError("Exclusive directory rename unavailable")
        rename.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        rename.restype = ctypes.c_int
        result = rename(parent_fd, source, parent_fd, dest, flags)
        if result:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
