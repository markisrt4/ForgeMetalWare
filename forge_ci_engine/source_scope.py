"""Resolve consumer-owned files independently of individual quality tools."""

import os
import subprocess
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath


@dataclass(frozen=True)
class SourceScope:
    """Repository-relative owned paths and excluded paths with reasons."""

    root: Path
    files: tuple[Path, ...]
    excluded: tuple[tuple[Path, str], ...]


def _git(root: Path, *args: str) -> bytes:
    """Read Git metadata without recursing into submodules."""
    return subprocess.check_output(["git", *args], cwd=root)


def _patterns(values: tuple[str, ...]) -> tuple[str, ...]:
    """Validate repository-relative exclusion patterns."""
    result = []
    for value in values:
        path = PurePosixPath(value)
        if not value or path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError(f"Invalid scope exclusion: {value!r}")
        result.append(path.as_posix())
    return tuple(result)


def _matches(path: Path, patterns: tuple[str, ...]) -> bool:
    """Match a path or any ancestor against repository-relative patterns."""
    return any(
        fnmatchcase(candidate.as_posix(), pattern)
        for candidate in (path, *path.parents)
        for pattern in patterns
    )


def resolve_scope(
    root: Path,
    *,
    exclusions: tuple[str, ...] = (),
    subsystems: tuple[str, ...] = (),
) -> SourceScope:
    """Resolve tracked and nonignored untracked regular files; fail on Git errors."""
    root = root.resolve(strict=True)
    top = Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\n")))
    if top.resolve() != root:
        raise ValueError("Source scope requires a Git repository root")
    patterns = _patterns(exclusions)
    boundaries = _patterns(subsystems)
    gitlinks = {
        Path(os.fsdecode(record.split(b"\t", 1)[1]))
        for record in _git(root, "ls-files", "--stage", "-z").split(b"\0")
        if record.startswith(b"160000 ")
    }
    names = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    candidates = {Path(os.fsdecode(name)) for name in names.split(b"\0") if name}
    owned: list[Path] = []
    excluded: list[tuple[Path, str]] = []
    for path in sorted(candidates | gitlinks):
        reason = _exclusion_reason(root, path, gitlinks, patterns, boundaries)
        if reason:
            excluded.append((path, reason))
        else:
            owned.append(path)
    return SourceScope(root, tuple(owned), tuple(excluded))


def _exclusion_reason(
    root: Path,
    path: Path,
    gitlinks: set[Path],
    patterns: tuple[str, ...],
    boundaries: tuple[str, ...],
) -> str:
    """Reject foreign ownership and indirect or nonregular inputs."""
    if path.is_absolute() or ".." in path.parts:
        return "unsafe path"
    ancestors = (path, *path.parents)
    if any(parent in gitlinks for parent in ancestors):
        return "Git submodule"
    if _matches(path, boundaries):
        return "independent subsystem"
    if _matches(path, patterns):
        return "configured exclusion"
    for parent in ancestors:
        if parent == Path("."):
            continue
        candidate = root / parent
        if candidate.is_symlink():
            return "symbolic link"
        if candidate.is_dir() and os.path.lexists(candidate / ".git"):
            return "nested Git repository"
    candidate = root / path
    if not candidate.is_file():
        return "missing or nonregular file"
    return ""
