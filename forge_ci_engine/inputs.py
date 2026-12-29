"""Fingerprint Git-visible working files independently of commit identity."""

import hashlib
import os
import stat
import subprocess
from pathlib import Path


def snapshot(root: Path, entries: dict[str, str] | None = None) -> str:
    """Reject links, submodules and special files whose inputs are unbounded."""
    listing = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        stderr=subprocess.DEVNULL,
    )
    if entries is not None:
        # Git normally hides compiled extensions. Their behavior is opaque to coverage.
        listing += subprocess.check_output(
            [
                "git",
                "ls-files",
                "-z",
                "--others",
                "--ignored",
                "--exclude-standard",
                "--",
                "*.so",
                "*.so.*",
                "*.pyd",
                "*.dylib",
            ],
            cwd=root,
            stderr=subprocess.DEVNULL,
        )
    digest = hashlib.sha256()
    parents: set[Path] = set()
    for name in sorted(set(listing.split(b"\0")) - {b""}):
        path = root / os.fsdecode(name)
        try:
            info = path.lstat()
            mode = info.st_mode
        except FileNotFoundError:
            continue
        if path.parent not in parents:
            if path.parent.resolve() != path.parent:
                raise ValueError("Unsafe or indirect input")
            parents.add(path.parent)
        if not stat.S_ISREG(mode):
            raise ValueError("Unsafe or indirect input")
        local = False
        if entries is not None and path.suffix == ".py":
            source = path.read_bytes()
            content = hashlib.sha256(source).digest()
            local = path.name not in {"conftest.py", "__init__.py"} and b"fixture" not in source
        elif info.st_size <= 65536:
            content = hashlib.sha256(path.read_bytes()).digest()
        else:
            with path.open("rb") as stream:
                content = hashlib.file_digest(stream, "sha256").digest()
        record = mode.to_bytes(4, "big") + content
        if entries is not None:
            entries[os.fsdecode(name)] = ("py:" if local else "global:") + record.hex()
        digest.update(name + b"\0" + record)
    return digest.hexdigest()
