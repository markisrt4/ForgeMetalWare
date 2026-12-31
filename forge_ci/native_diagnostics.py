"""Persist native validation output and report failed stages."""

from __future__ import annotations

import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path
from typing import IO, Any, Literal

from forge_ci.aggregate import diagnostic_ranges, validation_summary
from forge_ci.clipboard import bounded_report, copy, quality_report
from forge_ci.clipboard_session import submit
from forge_ci.policy import DEFAULT_LOG_RETENTION, DOCUMENTATION_WARNING
from forge_core.clipboard_progress import plan_record, stage_record
from forge_core.diagnostic_store import DiagnosticStore
from forge_core.diagnostics import command_summary
from forge_core.executions import performance_line, record, revision
from forge_core.lifecycle import describe_exit
from forge_core.live_report import LiveReport, StageEvent
from forge_core.monitor import StageMonitor
from forge_core.process_control import run_owned
from forge_core.resources import detect
from forge_core.work_activity import WorkActivity

_standard_runner = subprocess.run


_active_log: ContextVar[IO[bytes] | None] = ContextVar("native_log", default=None)


_active_renderer: ContextVar[LiveReport | None] = ContextVar("native_renderer", default=None)


_reports: ContextVar[list[dict[str, Any]] | None] = ContextVar("native_reports", default=None)


_allocations: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "native_allocations", default=None
)


_observations: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "native_observations", default=None
)


def activity() -> WorkActivity | None:
    """Capture the active observer before entering executor threads."""
    renderer = _active_renderer.get()
    return renderer.activity_owner().work if renderer else None


def observe(stage: str, **fields: Any) -> dict[str, Any]:
    """Retain structured stage measurements in the active execution."""
    if "status" in fields:
        status = fields["status"]
        fields["outcome"] = describe_exit(status, []).stage
    work = activity()
    if work and work.operation == stage:
        work.clock.transition(StageEvent(stage, "DONE", fields.get("seconds", 0)), time.monotonic())
    row = {"stage": stage, **fields}
    records = _observations.get()
    if records is not None:
        records.append(row)
    return row


def native_workers(
    settings: dict[str, Any],
    workload: Literal["build", "analysis", "ctest"],
    *,
    work_items: int | None = None,
) -> int:
    """Use the same decision for the command, live status and execution history."""
    jobs = settings.get("jobs")
    memory = settings.get("memory_mib", 512)
    if workload == "ctest":
        testing = settings.get("testing", {})
        memory = testing.get("memory_mib", 256)
        jobs = testing.get("jobs", jobs)
    elif workload == "analysis":
        memory = settings.get("analysis_memory_mib", 1024)
        jobs = settings.get("analysis_jobs", jobs)
    decision = detect().allocate(
        jobs, memory, settings.get("_requested_jobs"), work_items=work_items
    )
    records = _allocations.get()
    if records is not None:
        records.append(
            {
                "workload": workload,
                "work_items": work_items,
                "directory": settings.get("directory", "build/forge-ci"),
                **asdict(decision),
            }
        )
    capacity = decision.capacity
    available = "unknown" if capacity.available_mib is None else f"{capacity.available_mib}MiB"
    progress(
        f"Native {workload} requested={decision.requested or 'auto'} "
        f"configured={decision.configured or 'default'} allocated={decision.allocated} "
        f"budget={memory}MiB available={available} reserve={decision.reserve_mib}MiB "
        f"cpus={capacity.logical} affinity={capacity.affinity} physical={capacity.physical} "
        f"quota={capacity.quota} limits={','.join(decision.limiting_factors)}"
    )
    return decision.allocated


def report_tests(summary: dict[str, Any]) -> None:
    """Keep the same counts in the terminal, clipboard and execution history."""
    reports = _reports.get()
    if reports is not None:
        reports.append(summary)
    progress(_test_summary(summary))
    for case in summary["cases"]:
        if case["outcome"] != "passed":
            progress(f"{case['outcome']} {case['name']} {case['seconds']:.3f}s")


def _test_summary(summary: dict[str, Any]) -> str:
    counts = " ".join(
        f"{key}={summary[key]}" for key in ("passed", "failures", "skipped", "disabled")
    )
    return (
        f"CTest {counts} suite={summary['seconds']:.3f}s "
        f"testcases={summary['testcase_seconds']:.3f}s wall={summary['wall_seconds']:.3f}s"
    )


def progress(message: str) -> None:
    """Include native performance observations in live and retained diagnostics."""
    data = (message + "\n").encode()
    renderer = _active_renderer.get()
    if renderer:
        renderer.output(data)
    else:
        print(message, flush=True)
    log = _active_log.get()
    if log:
        log.write(data)


def start_stage_monitor(pid: int, emit: Callable[[str], None]) -> Callable[[], str]:
    """Attach shared telemetry to the native validation command."""
    monitor = StageMonitor(pid, emit=emit)
    monitor.start()
    return monitor.finish


def run_logged(
    runner: Callable[..., subprocess.CompletedProcess[Any]],
    command: list[str],
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Capture native tool output when a diagnostic session is active."""
    summaries: list[str] = []
    renderer = _active_renderer.get()
    if runner is _standard_runner:
        runner = run_owned
        if renderer is not None and (kwargs.get("env") or {}).get("FORGE_STAGE_STREAM") != "1":
            live_sink = renderer.performance_sink()

            def telemetry(message: str) -> None:
                if message.startswith("Forge live "):
                    live_sink(message)
                else:
                    summaries.append(message)
                    renderer.performance(message)

            kwargs["telemetry"] = telemetry
            kwargs["start_monitor"] = start_stage_monitor
    log = _active_log.get()
    if log is None:
        return runner(command, **kwargs)
    heading = "+ " + shlex.join(command)
    if renderer is not None:
        renderer.output((command_summary(heading) + "\n").encode())
    else:
        print(command_summary(heading), flush=True)
    log.write((heading + "\n").encode())
    log.flush()
    try:
        return run_followed(log, renderer, runner, command, **kwargs)
    finally:
        for summary in summaries:
            log.write((summary + "\n").encode())
        log.flush()


def run_followed(
    log: IO[bytes],
    renderer: LiveReport | None,
    runner: Callable[..., subprocess.CompletedProcess[Any]],
    command: list[str],
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Follow subprocess output without changing the persistent log's write offset."""
    start = log.tell()
    finished = threading.Event()

    def follow() -> None:
        # Use a separate descriptor so reading cannot move the writer's offset.
        with Path(log.name).open("rb") as reader:
            reader.seek(start)
            pending = b""
            structured = (kwargs.get("env") or {}).get("FORGE_STAGE_STREAM") == "1"
            while True:
                chunk = reader.read(65536)
                if chunk:
                    if renderer is None:
                        print(chunk.decode("utf-8", errors="replace"), end="", flush=True)
                    elif structured:
                        pending += chunk
                        while b"\n" in pending:
                            line, pending = pending.split(b"\n", 1)
                            if (plan := plan_record(line)) is not None:
                                renderer.plan(plan)
                            elif transition := stage_record(line):
                                renderer.stage(StageEvent(*transition))
                            elif line.startswith((b"Forge live {", b"Forge peaks {")):
                                renderer.performance(line.decode(errors="replace"))
                            else:
                                renderer.output(line + b"\n")
                    else:
                        renderer.output(chunk)
                elif finished.wait(0.05) and reader.tell() >= os.fstat(reader.fileno()).st_size:
                    if pending and renderer is not None:
                        renderer.output(pending)
                    break

    errors: list[Exception] = []

    def monitor() -> None:
        try:
            follow()
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append(exc)

    follower = threading.Thread(target=monitor, daemon=True)
    follower.start()
    try:
        result = runner(command, stdout=log, stderr=subprocess.STDOUT, **kwargs)
    finally:
        try:
            log.flush()
        finally:
            finished.set()
            follower.join()
        log.seek(0, os.SEEK_END)
    if errors:
        raise OSError("Diagnostic log streaming failed") from errors[0]
    return result


def validate_native(
    root: Path,
    stages: list[tuple[str, Callable[[], int]]],
    *,
    fail_fast: bool,
    plain: bool = False,
    profile: str = "smart",
    skip_tests: bool = False,
    expected_variants: int = 0,
) -> int:
    """Execute native gates with persistent logs and focused clipboard diagnostics."""
    before = revision(root)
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
    if skip_tests:
        results.append(("Native tests", "SKIP", 0.0, None))
    labeled: list[tuple[str, int, int]] = []
    status = 0
    with tempfile.NamedTemporaryFile(
        mode="w+b",
        dir=directory,
        prefix="quality-native-",
        suffix=".log",
        delete=False,
    ) as log:
        renderer = LiveReport(
            plain=plain,
            stages=[name for name, _ in stages],
            title=f"{root.name} | Native validation",
        )
        renderer_token = _active_renderer.set(renderer)
        token = _active_log.set(log)
        reports: list[dict[str, Any]] = []
        report_token = _reports.set(reports)
        allocations: list[dict[str, Any]] = []
        observations: list[dict[str, Any]] = []
        observation_token = _observations.set(observations)
        allocation_token = _allocations.set(allocations)
        try:
            for name, action in stages:
                if status == 130 or (status and fail_fast):
                    results.append((name, "SKIP", 0.0, None))
                    renderer.stage(StageEvent(name, "SKIP"))
                    continue
                start = log.tell()
                started = time.monotonic()
                renderer.stage(StageEvent(name, "RUN"))
                if renderer.live is None:
                    renderer.output((name + "\n").encode())
                log.write((name + "\n").encode())
                try:
                    code = action()
                except KeyboardInterrupt:
                    renderer.cancel()
                    log.write(b"Native validation cancelled by user.\n")
                    log.flush()
                    code = 130
                except (
                    OSError,
                    ValueError,
                    TypeError,
                    subprocess.SubprocessError,
                ) as exc:
                    renderer.output((str(exc) + "\n").encode())
                    log.write((str(exc) + "\n").encode())
                    code = 1
                outcome = "CANCELLED" if code == 130 else "FAIL" if code else "PASS"
                if (name == "Native documentation" and code == DOCUMENTATION_WARNING) or (
                    name in {"Native formatting", "C++ naming"} and code == 3
                ):
                    outcome = "WARN"
                results.append((name, outcome, time.monotonic() - started, code))
                renderer.stage(StageEvent(name, results[-1][1], results[-1][2]))
                if code:
                    if outcome != "WARN":
                        status = 130 if code == 130 else 1
                    labeled.append((name, start, log.tell()))
        finally:
            was_live = renderer.live is not None
            renderer.close()
            _active_renderer.reset(renderer_token)
            _active_log.reset(token)
            _reports.reset(report_token)
            _observations.reset(observation_token)
            _allocations.reset(allocation_token)
        if profile in {"full", "release"}:
            complete = (
                expected_variants > 0
                and len(reports) == expected_variants
                and all(
                    row["mandatory"]
                    and row["passed"] > 0
                    and row["passed"] + row["disabled"] == row["discovered"]
                    for row in reports
                )
            )
            if not complete:
                status = status or 1
                log.write(b"Missing complete fresh native test evidence for every variant.\n")
            results.append(("Native tests", "PASS" if complete else "FAIL", 0.0, int(not complete)))
        status = record(
            root,
            "native",
            results,
            status,
            log,
            labeled,
            repr(sys.argv[1:]),
            before,
            profile,
            performance=renderer.performance_records,
            elapsed=renderer.duration(),
            observations=observations,
            native_tests=reports,
            native_allocations=allocations,
        )
        summary = validation_summary(
            results, status, elapsed=renderer.duration(), observations=observations
        ) + performance_line(renderer.performance_records)
        if reports:
            summary += "\n" + "\n".join(_test_summary(item) for item in reports)
        if not (was_live and status):
            print(summary, flush=True)
        log.write((summary + "\n").encode())
        log.flush()
        if status:
            focus = diagnostic_ranges(results, labeled)
            report = quality_report(root, log, focus, summary, log.name)
            if was_live:
                print(bounded_report(report).decode("utf-8", errors="replace"), flush=True)
            try:
                store = DiagnosticStore(root)
                store.append(report)
            except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
                print(f"Diagnostic storage unavailable: {exc}", file=sys.stderr)
            submit(report, copy)
        else:
            report = quality_report(root, log, [], summary, log.name)
            try:
                DiagnosticStore(root).append(report)
            except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
                print(f"Diagnostic storage unavailable: {exc}", file=sys.stderr)
            submit(report, copy)
        if not (was_live and status):
            print(f"Diagnostic log: {log.name}", flush=True)
        print("forge-clipboard --last", flush=True)
        print(
            f"forge-clipboard --full < {shlex.quote(log.name)}",
            flush=True,
        )
    return status
