"""Publish deterministic corrections from a clean tracked checkout."""

import os
import subprocess
from pathlib import Path


def git(root: Path, *args: str) -> bytes:
    """Run Git without shell interpretation."""
    return subprocess.check_output(["git", *args], cwd=root)


def identity(root: Path) -> tuple[bytes, bytes, bytes]:
    """Capture branch, revision and upstream."""
    return (
        git(root, "symbolic-ref", "HEAD").strip(),
        git(root, "rev-parse", "HEAD").strip(),
        git(root, "rev-parse", "--symbolic-full-name", "@{upstream}").strip(),
    )


def status(root: Path) -> bytes:
    """Return machine-readable working tree status."""
    return git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")


def snapshot(root: Path) -> tuple[bytes, bytes]:
    """Capture tracked corrections and reject unrelated file categories."""
    changes = status(root)
    for entry in changes.split(b"\0"):
        if entry and not entry.startswith(b" M "):
            raise ValueError(
                "Only unstaged modifications to tracked files may be published"
            )
    return changes, git(root, "diff", "--binary", "HEAD", "--")


class Publication:
    """Guard a single correction and validation transaction."""

    def __init__(self, root: Path, *, include_existing: bool = False) -> None:
        self.root = root
        self.include_existing = include_existing
        original = identity(root)
        if include_existing:
            snapshot(root)
        elif status(root):
            raise ValueError("fix --push requires a clean working tree")
        branch = os.fsdecode(original[0]).removeprefix("refs/heads/")
        remote = os.fsdecode(
            git(root, "config", "--get", f"branch.{branch}.remote").strip()
        )
        target = os.fsdecode(
            git(root, "config", "--get", f"branch.{branch}.merge").strip()
        )
        if remote == "." or not target.startswith("refs/heads/"):
            raise ValueError("A remote branch upstream is required")
        git(root, "fetch", "--", remote)
        self.upstream = git(root, "rev-parse", "@{upstream}").strip()
        if (
            subprocess.run(
                [
                    "git",
                    "merge-base",
                    "--is-ancestor",
                    os.fsdecode(self.upstream),
                    "HEAD",
                ],
                cwd=root,
                check=False,
            ).returncode
            != 0
        ):
            raise ValueError("Local branch is behind or diverged from its upstream")
        self.original = original
        self.remote = remote
        self.target = target
        self.corrected: tuple[bytes, bytes] | None = None

    def capture(self) -> None:
        """Record the exact contents before read-only validation."""
        if identity(self.root) != self.original:
            raise ValueError("Branch or revision changed during correction")
        self.corrected = snapshot(self.root)

    def finish(self) -> int:
        """Publish only the contents captured before successful validation."""
        root = self.root
        original = self.original
        corrected = self.corrected
        if (
            corrected is None
            or identity(root) != original
            or snapshot(root) != corrected
        ):
            raise ValueError("Files or branch changed during validation")
        git(root, "fetch", "--", self.remote)
        if self.upstream != git(root, "rev-parse", "@{upstream}").strip():
            raise ValueError("Upstream changed during validation")
        if not corrected[0]:
            if original[1] == self.upstream:
                print("No corrections to publish.")
                return 0
            return self.push()
        paths = [os.fsdecode(entry[3:]) for entry in corrected[0].split(b"\0") if entry]
        git(root, "--literal-pathspecs", "add", "--", *paths)
        if git(root, "diff", "--cached", "--binary", "HEAD", "--") != corrected[1]:
            raise ValueError("Staged corrections differ from validated changes")
        if git(root, "diff", "--binary", "--"):
            raise ValueError("Unstaged changes appeared before commit")
        message = (
            "chore: publish validated working tree changes"
            if self.include_existing
            else "style: apply deterministic quality corrections"
        )
        git(root, "commit", "-m", message)
        if status(root) or git(root, "rev-parse", "HEAD^").strip() != original[1]:
            raise ValueError("Unexpected changes after commit; refusing push")
        if git(root, "diff", "--binary", "HEAD^", "HEAD", "--") != corrected[1]:
            raise ValueError("Commit differs from validated corrections")
        return self.push()

    def push(self) -> int:
        """Publish using normal fast-forward-only Git push semantics."""
        subprocess.run(
            ["git", "push", "--", self.remote, f"HEAD:{self.target}"],
            cwd=self.root,
            check=True,
        )
        return 0
