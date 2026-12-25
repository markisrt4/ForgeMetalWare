"""Discover tracked native sources and run clang-format safely."""

from __future__ import annotations

import subprocess
from pathlib import Path

from forge_ci.environment import platform_tool
from forge_ci.native_diagnostics import run_logged
from forge_ci_engine.source_scope import configured_scope

SUFFIXES = frozenset({".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"})


def sources(root: Path, source_roots: list[str]) -> list[Path]:
    """Return tracked native files under explicitly configured directories."""
    root = root.resolve()
    if not source_roots:
        raise ValueError("Native source_roots must not be empty")
    directories: list[Path] = []
    for name in source_roots:
        directory = root / name
        if (
            not name
            or Path(name).is_absolute()
            or directory.resolve() != directory
            or not directory.is_relative_to(root)
            or not directory.is_dir()
        ):
            raise ValueError("Native source roots must be real repository directories")
        directories.append(directory)
    result = subprocess.run(["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True)
    scope = configured_scope(root)
    owned = set(scope.files)
    excluded = dict(scope.excluded)
    files: list[Path] = []
    for name in result.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        path = root / name
        if path.suffix.lower() not in SUFFIXES:
            continue
        if not any(path.is_relative_to(directory) for directory in directories):
            continue
        if excluded.get(Path(name)) in {"symbolic link", "missing or nonregular file"}:
            raise ValueError(f"Unsafe or missing native source: {name}")
        if Path(name) not in owned:
            continue
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Unsafe or missing native source: {name}")
        files.append(path)
    if not files:
        raise ValueError("No tracked native sources found")
    return sorted(set(files))


def format_sources(root: Path, source_roots: list[str], *, fix: bool = False) -> int:
    """Check or format tracked native files using repository style."""
    files = sources(root, source_roots)
    executable = platform_tool("clang-format")
    if executable is None:
        raise ValueError("clang-format is required for native formatting")
    style = root / ".clang-format"
    if style.resolve() != style or not style.is_file():
        raise ValueError("A repository-local .clang-format file is required")
    options = ["-i"] if fix else ["--dry-run", "--Werror"]
    status = 0
    for path in files:
        result = run_logged(
            subprocess.run,
            [executable, f"--style=file:{style}", *options, str(path)],
            cwd=root,
            check=False,
        )
        if result.returncode:
            status = 1
    return status
