"""Fingerprint Git-visible working files independently of commit identity."""

import hashlib
import os
import stat
import subprocess
from pathlib import Path


def snapshot(root: Path) -> str:
    """Reject links, submodules and special files whose inputs are unbounded."""
    listing = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
        stderr=subprocess.DEVNULL,
    )
    digest = hashlib.sha256()
    for name in sorted(set(listing.split(b"\0")) - {b""}):
        path = root / os.fsdecode(name)
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode) or path.resolve() != path:
            raise ValueError("Unsafe or indirect input")
        with path.open("rb") as stream:
            content = hashlib.file_digest(stream, "sha256").digest()
        digest.update(name + b"\0" + mode.to_bytes(4, "big") + content)
    return digest.hexdigest()
