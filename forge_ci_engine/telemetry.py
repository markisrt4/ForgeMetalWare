"""Report aggregate pytest timings without storing test identities or environment values."""

import json
import os
import time
from typing import Any

import pytest

from forge_core.resources import detect


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--forge-require-native", action="store_true")
    parser.addoption("--forge-release-validation", action="store_true")


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("forge_release_validation"):
        for option in (
            "collectonly",
            "keyword",
            "markexpr",
            "lf",
            "stepwise",
            "deselect",
            "ignore",
            "ignore_glob",
        ):
            if config.getoption(option, default=False):
                raise pytest.UsageError(f"Release validation forbids test filtering ({option})")
    if not hasattr(config, "workerinput"):
        config.pluginmanager.register(Measurements())


class Measurements:
    def __init__(self) -> None:
        self.start = time.perf_counter()
        self.available = detect().available_mib
        self.ready: float | None = None
        self.collected: float | None = None
        self.first: float | None = None
        self.failures = 0
        self.workers = 0
        self.executed = 0
        self.native_skipped = False
        self.duration = 0.0
        self.phases: dict[str, float] = {}
        self.worker_time: dict[str, float] = {}
        self.last_ready: float | None = None
        self.last_report: float | None = None

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodeready(self) -> None:
        self.workers += 1
        self.last_ready = time.perf_counter()
        if self.ready is None:
            self.ready = time.perf_counter()

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, error: Any) -> None:
        self.failures += int(bool(error))

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self) -> None:
        self.collected = time.perf_counter()

    def pytest_collection_finish(self) -> None:
        self.collected = time.perf_counter()

    def pytest_runtest_logstart(self) -> None:
        if self.first is None:
            self.first = time.perf_counter()

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped and "test_native_" in report.nodeid:
            self.native_skipped = True
        if report.when == "call":
            self.executed += 1
        self.duration += report.duration
        self.last_report = time.perf_counter()
        phase = report.when
        self.phases[phase] = self.phases.get(phase, 0.0) + report.duration
        worker = getattr(report, "worker_id", "controller")
        self.worker_time[worker] = self.worker_time.get(worker, 0.0) + report.duration

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if (
            exitstatus == 0
            and session.config.getoption("forge_release_validation")
            and (not self.executed or self.failures)
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        if self.native_skipped and session.config.getoption("forge_require_native"):
            print("Native integration tests skipped")
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is None:
            return
        elapsed = time.perf_counter() - self.start
        data = {
            "workers": max(self.workers, 1),
            "profile": os.getenv("FORGE_PYTEST_PROFILE"),
            "requested": os.getenv("FORGE_PYTEST_REQUESTED"),
            "allocated": session.config.getoption("numprocesses", default=None) or 1,
            "distribution": session.config.getoption("dist", default="no"),
            "phase_s": {k: round(v, 4) for k, v in self.phases.items()},
            "worker_s": {k: round(v, 4) for k, v in self.worker_time.items()},
            "last_worker_ready_s": round(self.last_ready - self.start, 4)
            if self.last_ready
            else None,
            "shutdown_s": round(elapsed - (self.last_report - self.start), 4)
            if self.last_report
            else None,
            "worker_failures": self.failures,
            "available_mib": self.available,
            "selected": session.testscollected,
            "executed_calls": self.executed,
            "not_evaluated": max(0, session.testscollected - self.executed),
            "elapsed_s": round(elapsed, 4),
            "aggregate_test_s": round(self.duration, 4),
            "first_worker_ready_s": round(self.ready - self.start, 4) if self.ready else None,
            "collection_complete_s": round(self.collected - self.start, 4)
            if self.collected
            else None,
            "first_test_s": round(self.first - self.start, 4) if self.first else None,
        }
        reporter.write_line("Forge pytest " + json.dumps(data, sort_keys=True))
