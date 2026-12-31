"""Discover tracked native sources and run clang-format safely."""

from __future__ import annotations

import subprocess
from pathlib import Path
from xml.etree import ElementTree

from forge_ci.environment import platform_tool
from forge_ci.native_diagnostics import progress, run_logged
from forge_ci.native_policy import source_directories
from forge_ci_engine.source_scope import configured_scope
from forge_core.process_control import run_owned

SUFFIXES = frozenset({".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"})


def sources(root: Path, source_roots: list[str]) -> list[Path]:
    """Return tracked native files under explicitly configured directories."""
    root = root.resolve()
    directories = source_directories(root, source_roots)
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


def format_sources(
    root: Path, source_roots: list[str], *, fix: bool = False, advisory: bool = False
) -> int:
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
        if advisory and not fix:
            result = run_owned(
                [executable, f"--style=file:{style}", "--output-replacements-xml", str(path)],
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if result.stderr:
                progress(result.stderr.decode(errors="replace"))
            if result.returncode or result.stderr:
                return 1
            try:
                report = ElementTree.fromstring(result.stdout)
            except ElementTree.ParseError as exc:
                raise ValueError("Invalid clang-format report") from exc
            if report.tag != "replacements" or report.get("incomplete_format") != "false":
                raise ValueError(f"Incomplete clang-format result for {path}")
            if len(report):
                progress(f"{path}: {len(report)} formatting changes suggested")
                status = 3
            continue
        result = run_logged(
            subprocess.run,
            [executable, f"--style=file:{style}", *options, str(path)],
            cwd=root,
            check=False,
        )
        if result.returncode:
            status = 1
    return status
