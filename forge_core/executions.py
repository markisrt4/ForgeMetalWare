"""Record bounded validation history independently of clipboard delivery."""

import hashlib
import json
import math
import re
import sqlite3
import subprocess
import sys
import time
from contextvars import ContextVar
from pathlib import Path
from typing import IO, Any

from forge_core.clipboard import sanitize_report
from forge_core.diagnostic_store import DiagnosticStore
from forge_core.diagnostics import findings
from forge_core.lifecycle import describe_exit, stage_progress

Stage = tuple[str, str, float, int | None]


qualification_stages: ContextVar[dict[str, list[Stage]] | None] = ContextVar(
    "qualification_stages", default=None
)


def revision(root: Path) -> tuple[str | None, bool]:
    """Capture the exact checkout and distinguish local edits from commit evidence."""
    if not (root / ".git").exists():
        return None, True

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=root, stderr=subprocess.DEVNULL, text=True, errors="replace"
        ).strip()

    try:
        return git("rev-parse", "--verify", "HEAD"), bool(git("status", "--porcelain"))
    except (OSError, subprocess.CalledProcessError):
        return None, True


def performance_summary(commands: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate sampled extrema, not simultaneous memory or CPU totals."""
    peaks: dict[str, int | float] = {}
    count = 0
    partial = 0
    measured = 0
    sample_intervals = 0
    utilization: dict[str, list[float]] = {}
    for command in commands:
        report = command.get("report")
        if not isinstance(report, dict) or report.get("schema_version") != 1:
            continue
        samples = report.get("count")
        if type(samples) is not int or samples <= 0:
            continue
        measured += 1
        count += samples
        sample_intervals += samples - 1
        intervals = report.get("partial_tree_intervals")
        if type(intervals) is int and intervals >= 0:
            partial += intervals
        for key in ("host_cpu", "process_cpu", "tree_cpu"):
            metric = report.get(key)
            if not isinstance(metric, dict):
                continue
            average = metric.get("average_percent")
            duration = metric.get("observed_seconds")
            peak = metric.get("peak_percent")
            if (
                not isinstance(average, (int, float))
                or not isinstance(duration, (int, float))
                or not isinstance(peak, (int, float))
                or any(isinstance(value, bool) for value in (average, duration, peak))
                or not all(math.isfinite(value) for value in (average, duration, peak))
                or duration <= 0
            ):
                continue
            totals = utilization.setdefault(key, [0.0, 0.0, 0.0])
            totals[0] += average * duration
            totals[1] += duration
            totals[2] = max(totals[2], peak)
        extrema = report.get("peaks")
        if not isinstance(extrema, dict):
            continue
        for key, value in extrema.items():
            if type(value) not in (int, float) or not math.isfinite(value):
                continue
            if key not in peaks:
                peaks[key] = value
            elif key == "minimum_available_bytes":
                peaks[key] = min(peaks[key], value)
            else:
                peaks[key] = max(peaks[key], value)
    return {
        "measured_commands": measured,
        "samples": count,
        "partial_tree_intervals": partial,
        "sample_intervals": sample_intervals,
        "sampled_extrema": peaks,
        "utilization": {
            key: {
                "average_percent": totals[0] / totals[1],
                "observed_seconds": totals[1],
                "peak_percent": totals[2],
            }
            for key, totals in utilization.items()
        },
    }


def performance_line(commands: list[dict[str, Any]]) -> str:
    """Summarize sampled commands for the text report without repeating snapshots."""
    metrics = performance_summary(commands)
    if not metrics["samples"]:
        return ""
    fields = [f"{metrics['samples']} samples", f"{metrics['measured_commands']} commands"]
    fields.extend(f"{key}={value}" for key, value in metrics["sampled_extrema"].items())
    return "\nForge performance: " + ", ".join(fields)


def performance_by_stage(commands: list[dict[str, Any]]) -> dict[str, Any]:
    """Group command observations by their owning validation stage."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for command in commands:
        stage = command.get("stage")
        if isinstance(stage, str) and stage:
            groups.setdefault(stage, []).append(command)
    return {stage: performance_summary(group) for stage, group in groups.items()}


def record(
    root: Path,
    adapter: str,
    stages: list[Stage],
    status: int,
    log: IO[bytes],
    ranges: list[tuple[str, int, int]],
    scope: str,
    before: tuple[str | None, bool] | None = None,
    profile: str = "smart",
    *,
    performance: list[dict[str, Any]] | None = None,
    elapsed: float | None = None,
    native_tests: list[dict[str, Any]] | None = None,
    observations: list[dict[str, Any]] | None = None,
    native_allocations: list[dict[str, Any]] | None = None,
) -> int:
    """Resolve only gates rerun successfully with the same invocation and configuration."""
    after = revision(root)
    initial, dirty = before or after
    if initial != after[0] and profile in {"full", "release"}:
        stages.append(("Revision changed during validation", "FAIL", 0.0, 1))
        status = status or 1
    exact = bool(initial and initial == after[0] and not dirty and not after[1])
    collected = qualification_stages.get()
    if collected is not None and profile == "release" and exact and not status:
        collected[adapter] = stages.copy()
    print(f"Validation {profile} | {initial or 'unknown'} | {'clean' if exact else 'unverified'}")
    try:
        config = root / "forge-ci.toml"
        identity = hashlib.sha256(
            scope.encode() + b"\0" + (config.read_bytes() if config.is_file() else b"")
        ).hexdigest()
        store = DiagnosticStore(root)
        position = log.tell()
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            details: dict[str, list[str]] = {}
            for label, start, end in ranges:
                log.seek(start)
                # Start the bounded sample after the argv line, even for huge file lists.
                if end - start >= 2 and log.read(2) == b"+ ":
                    log.readline(end - log.tell())
                    start = log.tell()
                log.seek(start)
                text = log.read(min(end - start, 65536)).decode(errors="replace")
                if end - start > 65536:
                    log.seek(end - 65536)
                    text += "\n[intermediate output omitted]\n" + log.read(65536).decode(
                        errors="replace"
                    )
                safe = sanitize_report(text.encode()).decode()
                details.setdefault(label, []).extend(findings(label, safe))
            log.seek(position)
            outcomes = [row[1] for row in stages]
            result = describe_exit(status, outcomes)
            payload = json.dumps(
                {
                    "adapter": adapter,
                    **({"native_tests": native_tests} if native_tests else {}),
                    **({"native_allocations": native_allocations} if native_allocations else {}),
                    "profile": profile,
                    "revision": initial,
                    "final_revision": after[0],
                    "clean_revision": exact,
                    "scope": identity,
                    "status": status,
                    "outcome": result.state,
                    "reason": result.reason,
                    "recommended_action": result.action,
                    "progress": stage_progress(outcomes),
                    **({"seconds": elapsed} if elapsed is not None else {}),
                    "performance": {
                        "schema": 1,
                        "commands": performance or [],
                        **({"observations": observations} if observations else {}),
                        "summary": performance_summary(performance or []),
                        "stages": performance_by_stage(performance or []),
                    },
                    "stages": [
                        {"name": n, "outcome": o, "seconds": t, "code": c} for n, o, t, c in stages
                    ],
                }
            )
            db.execute("INSERT INTO executions VALUES (?,?,?)", (store.branch, now, payload))
            for name, outcome, _, _ in stages:
                key = (store.branch, adapter, identity, name)
                if outcome == "PASS" and all(o == "PASS" for n, o, _, _ in stages if n == name):
                    db.execute(
                        "UPDATE issues SET resolved=? WHERE branch=? AND adapter=? AND scope=? AND stage=? AND resolved IS NULL",
                        (now, *key),
                    )
            for table in ("executions", "issues"):
                db.execute(f"DELETE FROM {table} WHERE created < ?", (now - 2592000,))
            for name, outcome, _, _ in stages:
                if outcome not in {"WARN", "FAIL"}:
                    continue
                lines = details.get(name, [])
                for line in dict.fromkeys(lines or [name]):
                    body = re.sub(r"\b\d+\.\d+s\b", "<time>", line)[:4096]
                    db.execute(
                        "INSERT OR REPLACE INTO issues VALUES (?,?,?,?,?,?,NULL)",
                        (store.branch, adapter, identity, name, body, now),
                    )
            for table, limit in (("executions", 100), ("issues", 2000)):
                db.execute(
                    f"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} ORDER BY created DESC LIMIT -1 OFFSET ?)",
                    (limit,),
                )
    except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        print(f"Execution history unavailable: {exc}", file=sys.stderr)
    return status
