"""Record pytest progress so Forge CI can report failures after a forced stop."""

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pytest import CollectReport, TestReport

EVENTS_PATH = "FORGE_CI_PYTEST_EVENTS"


def _record(event: str, nodeid: str) -> None:
    target = os.environ.get(EVENTS_PATH)
    if target:
        with Path(target).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps([event, nodeid]) + "\n")


def pytest_runtest_logstart(nodeid: str) -> None:
    """Record a test before pytest enters its setup phase."""
    _record("start", nodeid)


def pytest_runtest_logfinish(nodeid: str) -> None:
    """Record a test after its teardown phase completes."""
    _record("finish", nodeid)


def pytest_runtest_logreport(report: "TestReport") -> None:
    """Record failures from setup, test execution, and teardown."""
    if report.failed:
        _record("fail", f"{report.nodeid} ({report.when})")
    elif report.skipped:
        _record("skip", report.nodeid)
    elif report.when == "call":
        _record("pass", report.nodeid)


def pytest_sessionfinish(exitstatus: int) -> None:
    """A process exit alone does not prove pytest finished its session."""
    _record("complete", str(exitstatus))


def pytest_collectreport(report: "CollectReport") -> None:
    """Record errors raised while collecting tests."""
    if report.failed:
        _record("fail", f"{report.nodeid or '<session>'} (collection)")


def failure_details(path: Path, *, timed_out_after: int | None = None) -> list[str]:
    """Summarize recorded failures and show progress for an incomplete run."""
    failures: dict[str, None] = {}
    active: dict[str, None] = {}
    last_finished = None
    if path.is_file():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if not line.endswith("\n"):
                    break  # A forced stop may leave the last event incomplete.
                try:
                    event, nodeid = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, str) or not isinstance(nodeid, str):
                    continue
                if event == "fail":
                    failures.setdefault(nodeid)
                elif event == "start":
                    active.setdefault(nodeid)
                elif event == "finish":
                    active.pop(nodeid, None)
                    last_finished = nodeid

    details = []
    if timed_out_after is not None:
        details.append(f"Pytest exceeded {timed_out_after} seconds. Forge CI stopped the suite.")
        if active:
            details.append(f"Last test still in progress: {next(reversed(active))}")
        elif last_finished:
            details.append(f"Last completed test: {last_finished}")
        else:
            details.append("Pytest did not report starting a test before the timeout.")
    if failures:
        details.append("Pytest failures:")
        details.extend(f"  {nodeid}" for nodeid in list(failures)[:10])
        if len(failures) > 10:
            details.append(f"  {len(failures) - 10} more in the diagnostic log")
    return details
