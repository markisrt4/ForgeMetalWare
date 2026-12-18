"""Synchronize an existing branch without discarding developer changes."""

import subprocess
from pathlib import Path


def git(root: Path, *args: str) -> str:
    """Execute Git and return its output, stopping on failure."""
    return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=120).strip()


def synchronize(root: Path) -> str:
    """Fast-forward a clean checkout to its existing origin branch."""
    branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    if git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Working tree is dirty; commit or stash changes before --sync.")
    git(root, "fetch", "origin")
    remote = git(root, "rev-parse", "--verify", f"refs/remotes/origin/{branch}")
    git(root, "switch", branch)
    git(root, "pull", "--ff-only", "origin", branch)
    revision = git(root, "rev-parse", "HEAD")
    if revision != remote:
        raise ValueError("HEAD differs from fetched origin revision; validation stopped.")
    if git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Working tree changed during synchronization.")
    return revision
