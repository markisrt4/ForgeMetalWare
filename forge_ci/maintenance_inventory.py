"""Keep maintenance writes within the original tracked source boundary."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from forge_ci.publish import git
from forge_ci_engine.source_scope import configured_scope


@dataclass(frozen=True)
class Entry:
    mode: bytes
    oid: bytes

    @property
    def kind(self) -> str:
        return {
            b"100644": "regular file",
            b"100755": "regular file",
            b"120000": "symbolic link",
            b"160000": "Git submodule",
        }.get(self.mode, "unsupported index entry")


def entries(root: Path) -> dict[str, Entry]:
    result = {}
    for record in git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if record:
            header, raw = record.split(b"\t", 1)
            mode, oid, stage = header.split()
            name = os.fsdecode(raw)
            if stage != b"0":
                raise ValueError(f"Unmerged maintenance path {name} (index stage {stage!r})")
            result[name] = Entry(mode, oid)
    return result


def kind(root: Path, name: str) -> str:
    """Inspect components from the root, never following a link."""
    path = Path(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or path.as_posix() != name:
        return "unsafe path"
    current = root
    for part in path.parts:
        current /= part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            return "missing"
        if stat.S_ISLNK(mode):
            return "symbolic link"
        if stat.S_ISDIR(mode):
            if os.path.lexists(current / ".git"):
                return "nested Git repository"
            continue
        if current == root / path and stat.S_ISREG(mode):
            return "regular file"
        return "nonregular entry"
    return "directory"


def describe(root: Path, name: str) -> str:
    entry = entries(root).get(name)
    if entry and entry.kind != "regular file":
        return entry.kind
    return kind(root, name)


def isolate_links(candidate: Path, tracked: dict[str, Entry]) -> None:
    """Keep link blobs in the disposable index, inaccessible to external fixers."""
    for name, entry in tracked.items():
        if entry.kind == "symbolic link":
            actual = kind(candidate, name)
            if actual not in {"symbolic link", "regular file"}:
                raise ValueError(f"Cannot isolate {name} ({actual})")
            git(candidate, "update-index", "--skip-worktree", "--", name)
            (candidate / name).unlink()


def protected_entries(root: Path, tracked: dict[str, Entry]) -> dict[str, Entry]:
    owned = {p.as_posix() for p in configured_scope(root).files}
    return {
        name: entry
        for name, entry in tracked.items()
        if name not in owned or entry.kind != "regular file"
    }


def check_candidate(
    root: Path, protected: dict[str, Entry], expected: set[str] | None = None
) -> set[str]:
    """Reject boundary changes even when a delegated fixer bypasses scope."""
    current = entries(root)
    for name, entry in protected.items():
        if current.get(name) != entry:
            raise ValueError(f"Protected path changed: {name} ({entry.kind})")
        if entry.kind == "Git submodule" and kind(root, name) not in {"directory", "missing"}:
            raise ValueError(f"Unexpected checkout at {name} (Git submodule)")
        if entry.kind == "symbolic link" and kind(root, name) != "missing":
            raise ValueError(f"Recreated protected path: {name} (symbolic link)")
    for name, entry in protected_entries(root, current).items():
        if name not in protected:
            raise ValueError(f"Outside correction scope: {name} ({entry.kind})")
    if expected is not None and current.keys() != expected:
        name = min(current.keys() ^ expected)
        raise ValueError(f"Unexpected path change: {name} ({describe(root, name)})")
    return set(current)
