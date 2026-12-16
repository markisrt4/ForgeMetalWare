"""Run native analysis and tests against a shared CMake build."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from forge_ci.environment import platform_tool
from forge_ci.native_adapter import sources
from forge_ci.native_build import build_directory
from forge_ci.native_diagnostics import run_logged
from forge_core.resources import detect


def analyze(root: Path, roots: list[str], settings: dict[str, Any]) -> int:
    """Analyze tracked translation units represented in the compilation database."""
    target = build_directory(root, settings)
    database = target / "compile_commands.json"
    if database.resolve() != database or not database.is_file():
        raise ValueError("Run forge-ci build to generate compile_commands.json")
    executable = platform_tool("clang-tidy")
    if executable is None:
        raise ValueError("clang-tidy is required")
    entries = json.loads(database.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise TypeError("Invalid compilation database")
    compiled: set[Path] = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            raise TypeError("Invalid compilation database entry")
        directory = entry.get("directory")
        if not isinstance(directory, str) or not Path(directory).is_absolute():
            raise ValueError("Invalid compilation database directory")
        compiled.add((Path(directory) / entry["file"]).resolve())
    files = sorted(set(sources(root, roots)) & compiled)
    if not files:
        raise ValueError("No tracked translation units in compilation database")
    status = 0
    for path in files:
        result = run_logged(
            subprocess.run,
            [executable, "-p", str(target), "--warnings-as-errors=*", str(path)],
            cwd=root,
            check=False,
        )
        if result.returncode:
            status = 1
    return status


def test_native(root: Path, settings: dict[str, Any]) -> int:
    """Run CTest with bounded test duration and JUnit output."""
    target = build_directory(root, settings)
    if not (target / "CTestTestfile.cmake").is_file():
        raise ValueError("Run forge-ci build with CTest enabled")
    executable = platform_tool("ctest")
    if executable is None:
        raise ValueError("ctest is required")
    report = target / "forge-ci-tests.xml"
    if report.is_symlink():
        raise ValueError("Unsafe native test report path")
    return run_logged(
        subprocess.run,
        [
            executable,
            "--test-dir",
            str(target),
            "-C",
            settings.get("configuration", "Debug"),
            "--parallel",
            str(detect().workers(settings.get("jobs", 2), 1024)),
            "--timeout",
            "300",
            "--output-on-failure",
            "--no-tests=error",
            "--output-junit",
            str(report),
        ],
        cwd=root,
        check=False,
    ).returncode
