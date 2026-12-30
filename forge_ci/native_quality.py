"""Run native analysis and tests against a shared CMake build."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

from forge_ci.environment import platform_tool
from forge_ci.native_adapter import sources
from forge_ci.native_build import build_directory
from forge_ci.native_cache import Snapshot, tidy_key
from forge_ci.native_diagnostics import activity, native_workers, observe, progress, run_logged
from forge_core.resources import limit_nested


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
    hashes = Snapshot()
    hits = 0
    confirmed = Snapshot()
    cache = target / ".forge-tidy"
    smart = smart and not cache.is_symlink()
    pending: list[tuple[Path, str | None]] = []
    for path in files:
        key = tidy_key(database, path, executable, hashes) if smart else None
        if key and (cache / key).is_file() and not (cache / key).is_symlink():
            hits += 1
        else:
            pending.append((path, key))

    fingerprint_seconds = time.monotonic() - started
    workers = 0
    cancelled = Event()

    work = activity()
    unavailable = sum(key is None for _, key in pending)

    def check(path: Path) -> tuple[int, bytes]:
        if cancelled.is_set():
            return 130, b""
        if work:
            work.assignment(path.name)
        try:
            result = run_logged(
                subprocess.run,
                [executable, "-p", str(target), "--warnings-as-errors=*", str(path)],
                cwd=root,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cancelled=cancelled,
                env=environment,
            )
        except OSError as exc:
            return 1, f"{path}: {exc}".encode()
        finally:
            if work:
                work.assignment(None)
        if result.returncode in (130, -2):
            cancelled.set()
        return result.returncode, result.stdout

    successful = []
    if pending:
        workers = native_workers(settings, "analysis", work_items=len(pending))
        if work:
            work.begin("analysis", workers, len(pending))
            work.cache = (
                f"Cache {hits} hits · {len(pending) - unavailable} misses · {unavailable} bypassed"
            )
        environment = os.environ.copy()
        limit_nested(environment, workers)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            try:
                # Bound queued output as well as the number of active tools.
                for start in range(0, len(pending), workers):
                    batch = pending[start : start + workers]
                    jobs = [pool.submit(check, path) for path, _ in batch]
                    for (path, key), job in zip(batch, jobs, strict=True):
                        code, output = job.result()
                        if cancelled.is_set():
                            return 130
                        if output:
                            progress(output.decode(errors="replace").rstrip())
                        if code:
                            progress(f"clang-tidy failed ({code}): {path}")
                            status = 1
                        elif key:
                            successful.append((path, key))
            except KeyboardInterrupt:
                cancelled.set()
                return 130
            finally:
                cancelled.set()

    verification = time.monotonic()
    stable = 0
    for path, key in successful:
        if key == tidy_key(database, path, executable, confirmed) and not cache.is_symlink():
            stable += 1
            cache.mkdir(exist_ok=True)
            try:
                (cache / key).touch(exist_ok=False)
            except FileExistsError:
                pass
    observe(
        "analysis",
        status=status,
        executed=len(pending),
        seconds=time.monotonic() - started,
        fingerprint_seconds=fingerprint_seconds,
        verification_seconds=time.monotonic() - verification,
        workers=workers,
        hits=hits,
        misses=len(pending) - unavailable,
        bypassed=unavailable,
        unstable=len(successful) - stable,
        verified=stable,
    )
    progress(
        f"clang-tidy {hits}/{len(files)} cached in {time.monotonic() - started:.2f}s "
        f"misses={len(pending) - unavailable} bypassed={unavailable}"
    )
    return status


def test_native(
    root: Path,
    settings: dict[str, Any],
    *,
    changed: bool = False,
    filters: dict[str, str] | None = None,
    listing: bool = False,
    mandatory: bool = False,
) -> int:
    """Execute one CTest schedule and account for every discovered selection."""
    from forge_ci.native_build import source_directory
    from forge_ci.native_ctest import discover, results, select
    from forge_ci.native_diagnostics import report_tests
    from forge_ci.native_incremental import selected_tests

    if changed and (filters or listing):
        raise ValueError("Changed-test mode requires an unfiltered inventory")
    if mandatory and (changed or filters or listing):
        raise ValueError("Mandatory native validation requires complete execution")
    target = build_directory(root, settings)
    if not (target / "CTestTestfile.cmake").is_file():
        raise ValueError("Run forge-ci build with CTest enabled")
    executable = platform_tool("ctest")
    if executable is None:
        raise ValueError("ctest is required")
    report = target / "forge-ci-tests.xml"
    if report.is_symlink():
        raise ValueError("Unsafe native test report path")
    if not listing:
        report.unlink(missing_ok=True)
    configuration = settings.get("configuration", "Debug")
    command = [executable, "--test-dir", str(target), "-C", configuration]
    tests = discover(root, command)
    names = select(tests, filters or {})
    if changed:
        subset = selected_tests(
            root, target, tests, configuration, source_directory(root, settings)
        )
        if subset:
            names = set(subset)
        else:
            progress("Changed tests: insufficient dependency evidence, running complete suite")
    disabled = set()
    unavailable = set()
    for test in tests:
        name = test["name"]
        if name not in names:
            continue
        if listing:
            progress(
                f"{name} [{test['state']}] suite={test['suite']} "
                f"labels={test['meta'].get('LABELS', [])} executable={test['binary']}"
            )
        if test["state"] == "disabled":
            disabled.add(name)
        elif test["state"] == "unavailable":
            unavailable.add(name)
    if unavailable:
        raise ValueError(f"Unavailable CTest commands {sorted(unavailable)}. Check build targets.")
    if names == disabled:
        raise ValueError("Only disabled CTest tests selected")
    if listing:
        return 0
    if len(names) < len(tests):
        pattern = "^(" + "|".join(map(re.escape, sorted(names))) + ")$"
        command.extend(["-R", pattern])
    policy = settings.get("testing", {})
    slots = sum(
        max(1, int(test["meta"].get("PROCESSORS", 1)))
        for test in tests
        if test["name"] in names and test["name"] not in disabled
    )
    workers = native_workers(settings, "ctest", work_items=slots)
    progress(f"CTest selected={len(names)}/{len(tests)} workers={workers}")
    with tempfile.TemporaryDirectory(dir=target) as directory:
        fresh = Path(directory) / report.name
        created_ns = fresh.parent.stat().st_mtime_ns
        environment = os.environ.copy()
        limit_nested(environment, workers)
        for key in ("GTEST_FILTER", "GTEST_TOTAL_SHARDS", "GTEST_SHARD_INDEX", "GTEST_REPEAT"):
            environment.pop(key, None)
        started = time.monotonic()
        result = run_logged(
            subprocess.run,
            [
                *command,
                "--parallel",
                str(workers),
                "--timeout",
                str(policy.get("timeout", 300)),
                "--verbose",
                "--output-on-failure",
                "--no-tests=error",
                "--output-junit",
                str(fresh),
            ],
            env=environment,
            cwd=root,
            check=False,
        )
        wall_seconds = time.monotonic() - started
        if result.returncode == 130:
            observe("ctest", seconds=wall_seconds, workers=workers, status=130)
            return 130
        if fresh.is_file() and fresh.stat().st_mtime_ns < created_ns:
            raise ValueError("Stale CTest JUnit report")
        summary = results(fresh, names, disabled)
        fresh.replace(report)
    summary.update(
        directory=str(target),
        workers=workers,
        discovered=len(tests),
        mandatory=mandatory,
        wall_seconds=wall_seconds,
    )
    report_tests(summary)
    status = result.returncode or int(
        bool(summary["failures"])
        or not summary["passed"]
        or (mandatory and bool(summary["skipped"]))
    )
    observe(
        "ctest",
        seconds=wall_seconds,
        workers=workers,
        status=status,
        **{key: summary[key] for key in ("passed", "failures", "skipped", "disabled")},
    )
    return status
