"""Enumerate Git objects without checking out historical source."""

import subprocess
from collections.abc import Iterator
from pathlib import Path


def git_bytes(root: Path, *args: str) -> bytes:
    """Execute a read-only Git query without exposing diagnostic output."""
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True
    ).stdout


def changed_paths(root: Path, base: str) -> list[bytes]:
    """Return committed changed paths relative to a verified base commit."""
    commit = (
        git_bytes(root, "rev-parse", "--verify", "--end-of-options", base + "^{commit}")
        .decode("ascii")
        .strip()
    )
    return git_bytes(
        root,
        "diff",
        "--no-ext-diff",
        "--no-renames",
        "--name-only",
        "--diff-filter=ACMT",
        "-z",
        commit,
        "HEAD",
        "--",
    ).split(b"\0")


def historical_blobs(root: Path) -> Iterator[tuple[str, bytes]]:
    """Yield unique reachable blob and path pairs across local refs."""
    seen: set[tuple[str, bytes]] = set()
    commits = dict.fromkeys(
        git_bytes(root, "log", "--format=%T", "--all", "HEAD").splitlines()
    )
    for commit in commits:
        entries = git_bytes(root, "ls-tree", "-r", "-z", commit.decode("ascii")).split(
            b"\0"
        )
        for entry in entries:
            if not entry:
                continue
            metadata, path = entry.split(b"\t", 1)
            mode, kind, oid = metadata.split()
            if kind != b"blob" or mode == b"120000":
                oid = b""
            pair = (oid.decode("ascii"), path)
            if pair not in seen:
                seen.add(pair)
                yield pair
