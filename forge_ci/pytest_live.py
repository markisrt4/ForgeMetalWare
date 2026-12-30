"""Emit test progress events for Forge CI's interactive terminal display."""

from __future__ import annotations

import json
import os
import re
from typing import TYPE_CHECKING

import pytest

from forge_ci.live_output import EVENT
from forge_core.redaction import sanitize

if TYPE_CHECKING:
    from _pytest.main import Session
    from _pytest.reports import TestReport
    from _pytest.terminal import TerminalReporter

_reporter: TerminalReporter | None = None
_total = _completed = _failed = 0


def pytest_sessionstart(session: Session) -> None:
    """Initialize the controller reporter even when xdist owns collection."""
    global _reporter, _total, _completed, _failed
    _reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    _total = _completed = _failed = 0


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_node_collection_finished(node: object, ids: list[str]) -> None:
    """Use the shared collection size, not the sum across workers."""
    global _total
    _total = len(ids)


def pytest_collection_finish(session: Session) -> None:
    global _reporter, _total, _completed, _failed
    _reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    _total = len(session.items)
    _completed = _failed = 0


def pytest_runtest_logreport(report: TestReport) -> None:
    global _failed
    worker = getattr(report, "worker_id", None)
    if (
        _reporter is not None
        and isinstance(worker, str)
        and re.fullmatch(r"gw[0-9]+", worker)
        and report.when == "call"
        and (os.getenv("FORGE_TERMINAL_OWNER") or os.getenv("FORGE_STAGE_STREAM") == "1")
    ):
        detail = f"{worker} {report.outcome} {sanitize(report.nodeid)[:120]} ({report.duration:.2f}s)"
        _reporter.ensure_newline()
        _reporter.write_line("Forge live " + json.dumps({"work": [detail]}))
    if report.failed:
        _failed += 1


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_logstart(nodeid: str) -> None:
    if _reporter is not None:
        _reporter.ensure_newline()
        _reporter.write_line(EVENT + json.dumps([_completed, _total, _failed, nodeid]))


def pytest_runtest_logfinish(nodeid: str) -> None:
    global _completed
    _completed += 1
    if _reporter is not None:
        _reporter.ensure_newline()
        _reporter.write_line(EVENT + json.dumps([_completed, _total, _failed, nodeid]))
