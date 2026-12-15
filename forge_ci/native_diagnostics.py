"""Persist native validation output and report failed stages."""

from __future__ import annotations

import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path
from typing import IO, Any

from forge_ci.aggregate import validation_summary
from forge_ci.clipboard import copy, quality_report
from forge_ci.policy import DEFAULT_LOG_RETENTION
from forge_core.diagnostic_store import DiagnosticStore

_active_log: ContextVar[IO[bytes] | None] = ContextVar("native_log", default=None)


def run_logged(
    runner: Callable[..., subprocess.CompletedProcess[Any]],
    command: list[str],
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Capture native tool output when a diagnostic session is active."""
    log = _active_log.get()
    if log is None:
        return runner(command, **kwargs)
    heading = "+ " + shlex.join(command)
    print(heading, flush=True)
    log.write((heading + "\n").encode())
    log.flush()
    start = log.tell()
    try:
        return runner(command, stdout=log, stderr=subprocess.STDOUT, **kwargs)
    finally:
        log.seek(start)
        while chunk := log.read(65536):
            print(chunk.decode("utf-8", errors="replace"), end="", flush=True)
        log.seek(0, os.SEEK_END)


def validate_native(
    root: Path,
    stages: list[tuple[str, Callable[[], int]]],
    *,
    fail_fast: bool,
) -> int:
    """Execute native gates with persistent logs and focused clipboard diagnostics."""
    state = os.environ.get("XDG_STATE_HOME") or tempfile.gettempdir()
    directory = Path(state) / "forge-ci"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    cutoff = time.time() - DEFAULT_LOG_RETENTION * 86400
    for previous in directory.glob("quality-native-*.log"):
        try:
            if (
                not previous.is_symlink()
                and previous.is_file()
                and previous.stat().st_mtime < cutoff
            ):
                previous.unlink()
        except OSError as exc:
            print(f"Log retention warning: {exc}", file=sys.stderr)
    results: list[tuple[str, str, float, int | None]] = []
    ranges: list[tuple[int, int]] = []
    status = 0
    with tempfile.NamedTemporaryFile(
        mode="w+b",
        dir=directory,
        prefix="quality-native-",
        suffix=".log",
        delete=False,
    ) as log:
        token = _active_log.set(log)
        try:
            for name, action in stages:
                if status and fail_fast:
                    results.append((name, "SKIP", 0.0, None))
                    continue
                start = log.tell()
                started = time.monotonic()
                print(name, flush=True)
                log.write((name + "\n").encode())
                try:
                    code = action()
                except (
                    OSError,
                    ValueError,
                    TypeError,
                    subprocess.SubprocessError,
                ) as exc:
                    print(str(exc), file=sys.stderr)
                    log.write((str(exc) + "\n").encode())
                    code = 1
                results.append(
                    (name, "FAIL" if code else "PASS", time.monotonic() - started, code)
                )
                if code:
                    status = 1
                    ranges.append((start, log.tell()))
        finally:
            _active_log.reset(token)
        summary = validation_summary(results, status)
        print(summary, flush=True)
        log.write((summary + "\n").encode())
        log.flush()
        if status:
            report = quality_report(root, log, ranges, summary, log.name)
            try:
                store = DiagnosticStore(root)
                store.append(report)
                report = store.render()
            except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
                print(f"Diagnostic storage unavailable: {exc}", file=sys.stderr)
            if copy(report):
                print("Diagnostic report submitted to clipboard transport.", flush=True)
            else:
                print(
                    "Clipboard unavailable; diagnostic output remains available.",
                    file=sys.stderr,
                )
        print(f"Diagnostic log: {log.name}", flush=True)
        print(f"\nforge-clipboard --full < {shlex.quote(log.name)}", flush=True)
    return status
