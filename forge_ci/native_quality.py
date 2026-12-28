"""Run native analysis and tests against a shared CMake build."""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from forge_ci.environment import platform_tool
from forge_ci.native_adapter import sources
from forge_ci.native_build import build_directory
from forge_ci.native_cache import tidy_key
from forge_ci.native_diagnostics import progress, run_logged
from forge_core.resources import detect


def analyze(root: Path, roots: list[str], settings: dict[str, Any], *, smart: bool = False) -> int:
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
    started = time.monotonic()
    hashes: dict[Path, bytes] = {}
    hits = 0
    confirmed: dict[Path, bytes] = {}
    cache = target / ".forge-tidy"
    smart = smart and not cache.is_symlink()
    for path in files:
        key = tidy_key(database, path, executable, hashes) if smart else None
        if key and (cache / key).is_file() and not (cache / key).is_symlink():
            hits += 1
            continue
        result = run_logged(
            subprocess.run,
            [executable, "-p", str(target), "--warnings-as-errors=*", str(path)],
            cwd=root,
            check=False,
        )
        if result.returncode:
            status = 1
        elif key and key == tidy_key(database, path, executable, confirmed):
            cache.mkdir(exist_ok=True)
            try:
                (cache / key).touch(exist_ok=False)
            except FileExistsError:
                pass
    progress(
        f"clang-tidy {hits}/{len(files)} cached, {len(files) - hits} misses in {time.monotonic() - started:.2f}s"
    )
    return status


def test_native(root: Path, settings: dict[str, Any], *, changed: bool = False) -> int:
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
    selection = []
    if changed:
        from forge_ci.native_incremental import selected_tests

        names = selected_tests(root, target, executable, settings.get("configuration", "Debug"))
        if names:
            selection = ["-R", "^(" + "|".join(map(re.escape, names)) + ")$"]
        progress(
            f"Development test selection: {len(names) if names else 'full suite (insufficient dependency evidence)'}"
        )
    return run_logged(
        subprocess.run,
        [
            executable,
            *selection,
            "--test-dir",
            str(target),
            "-C",
            settings.get("configuration", "Debug"),
            "--parallel",
            str(detect().workers(settings.get("jobs", 8), 1024)),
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
