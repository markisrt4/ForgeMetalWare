"""Emit test progress events for Forge CI's interactive terminal display."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from forge_ci.live_output import EVENT

if TYPE_CHECKING:
    from _pytest.main import Session
    from _pytest.reports import TestReport
    from _pytest.terminal import TerminalReporter

_reporter: TerminalReporter | None = None
_total = _completed = _failed = 0


def pytest_collection_finish(session: Session) -> None:
    global _reporter, _total, _completed, _failed
    _reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    _total = len(session.items)
    _completed = _failed = 0


def pytest_runtest_logreport(report: TestReport) -> None:
    global _failed
    if report.failed:
        _failed += 1


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_logstart(nodeid: str) -> None:
    if _reporter is not None:
        _reporter.ensure_newline()
        _reporter.write_line(EVENT + json.dumps([_completed, _total, _failed, nodeid]))


def pytest_runtest_logfinish() -> None:
    global _completed
    _completed += 1
