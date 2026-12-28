"""Resolve consumer-owned files independently of individual quality tools."""

import os
import subprocess
import tomllib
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
    top = top.resolve()
    if top != root:
        if not root.is_relative_to(top) or not (root / "forge-ci.toml").is_file():
            raise ValueError("Source scope requires a Git root or declared subsystem")
        _, declared = _settings(top)
        if not _matches(root.relative_to(top), declared):
            raise ValueError("Source scope requires a Git root or declared subsystem")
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
    for part in path.parts[:-1]:
        if (
            part
            in {
                ".git",
                ".venv",
                "venv",
                ".tox",
                ".nox",
                "__pycache__",
                ".mypy_cache",
                ".pytest_cache",
                ".ruff_cache",
                "build",
                "dist",
                "node_modules",
            }
            or part.startswith(".venv-")
            or part.endswith(".egg-info")
        ):
            return "generated or environment directory"
    ancestors = (path, *path.parents)
    if any(parent in gitlinks for parent in ancestors):
        return "Git submodule"
    if _matches(path, boundaries):
        return "independent subsystem"
    if _matches(path, patterns):
        return "configured exclusion"
    for parent in reversed(ancestors):
        if parent == Path("."):
            continue
        candidate = root / parent
        if candidate.is_symlink():
            return "symbolic link"
        if candidate.is_dir() and os.path.lexists(candidate / "pyvenv.cfg"):
            return "Python virtual environment"
        if candidate.is_dir() and os.path.lexists(candidate / ".git"):
            return "nested Git repository"
    candidate = root / path
    if not candidate.is_file():
        return "missing or nonregular file"
    return ""


def scope_settings(settings: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Validate the shared source ownership policy."""
    if not isinstance(settings, dict) or settings.keys() - {"exclude", "subsystems"}:
        raise ValueError("Invalid [scope] policy; expected exclude and subsystems")
    values: list[tuple[str, ...]] = []
    for key in ("exclude", "subsystems"):
        entries = settings.get(key, [])
        if not isinstance(entries, list) or any(not isinstance(item, str) for item in entries):
            raise ValueError(f"scope.{key} must be an array of relative path patterns")
        values.append(_patterns(tuple(entries)))
    return values[0], values[1]


def _settings(root: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Read the repository's scope policy without following configuration links."""
    config = root / "forge-ci.toml"
    if config.is_symlink():
        raise ValueError("Unsafe source scope configuration")
    settings = tomllib.loads(config.read_text()) if config.exists() else {}
    return scope_settings(settings.get("scope", {}))


def configured_scope(root: Path) -> SourceScope:
    """Load the same ownership policy for every managed source operation."""
    exclusions, subsystems = _settings(root)
    return resolve_scope(root, exclusions=exclusions, subsystems=subsystems)


def _unversioned_scope(root: Path) -> SourceScope:
    """Support standalone validators on source archives without following foreign trees."""
    exclusions, subsystems = _settings(root)
    owned: list[Path] = []
    excluded: list[tuple[Path, str]] = []
    for directory, children, files in os.walk(root):
        for name in sorted(children + files):
            path = (Path(directory) / name).relative_to(root)
            reason = _exclusion_reason(root, path, set(), exclusions, subsystems)
            if name in children:
                if reason == "missing or nonregular file":
                    reason = ""
                if name in {".git", ".venv", "venv", "build", "dist", "__pycache__"} or (
                    name.startswith(".venv-") or name.endswith(".egg-info")
                ):
                    reason = "generated or environment directory"
                if reason:
                    children.remove(name)
                    excluded.append((path, reason))
            elif reason:
                excluded.append((path, reason))
            else:
                owned.append(path)
    return SourceScope(root, tuple(sorted(owned)), tuple(sorted(excluded)))


def validation_scope(target: Path, repository: Path | None = None) -> SourceScope:
    """Locate the owning policy or a standalone non-Git source tree."""
    target = target.resolve(strict=True)
    if repository is None:
        repository = next(
            (
                parent
                for parent in (target, *target.parents)
                if os.path.lexists(parent / ".git") or (parent / "forge-ci.toml").is_file()
            ),
            target,
        )
    root = repository.resolve(strict=True)
    if not target.is_relative_to(root):
        raise ValueError(f"Validation target outside consumer repository: {target}")
    if any(os.path.lexists(parent / ".git") for parent in (root, *root.parents)):
        return configured_scope(root)
    return _unversioned_scope(root)


def validation_files(
    target: Path, repository: Path | None = None, *, suffixes: tuple[str, ...] = ()
) -> list[Path]:
    """Select owned regular files below a stage's target directory."""
    scope = validation_scope(target, repository)
    directory = target.resolve()
    return [
        path
        for name in scope.files
        if (path := scope.root / name).is_relative_to(directory)
        and (not suffixes or path.suffix.lower() in suffixes)
    ]


def scope_report(scope: SourceScope) -> str:
    """Render explicit owned and excluded paths for advanced diagnostics."""
    lines = [f"Validation scope: {scope.root} ({len(scope.files)} owned files)"]
    lines.extend(f"  INCLUDE {path}" for path in scope.files)
    lines.extend(f"  EXCLUDE {path}: {reason}" for path, reason in scope.excluded)
    return "\n".join(lines)
