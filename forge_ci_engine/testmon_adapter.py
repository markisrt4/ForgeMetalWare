"""Restrict pytest-testmon 2.4.2 selection to previously completed tests."""

import fnmatch
import json
import os
from pathlib import Path
from typing import Any

import pytest


def pytest_configure(config: pytest.Config) -> None:
    """Allow explicit external and dynamic tests even under strict markers."""
    config.addinivalue_line("markers", "forge_always: run on every Forge development pass")


@pytest.hookimpl(trylast=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    """Collect every file so markers, parameter changes and unknown nodes are visible."""
    selector = session.config.pluginmanager.get_plugin("TestmonSelect")
    if selector is not None and os.environ.get("FORGE_TESTMON_PLAN"):
        selector.deselected_files.clear()
        selector.unlisted_files.clear()
        selector.checked_files.clear()


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Testmon determines stability. Forge can only remove tests from its skip set."""
    selector = config.pluginmanager.get_plugin("TestmonSelect")
    control = os.environ.get("FORGE_TESTMON_PLAN")
    if not control or selector is None:
        return
    plan = json.loads(Path(control).read_text())
    permitted = set(plan["passed"]).intersection(item.nodeid for item in items)
    changed = set(plan["changed"])
    for item in items:
        if (
            item.get_closest_marker("forge_always") is not None
            or item.nodeid.partition("::")[0] in changed
            or any(fnmatch.fnmatchcase(item.nodeid, pattern) for pattern in plan["always"])
        ):
            permitted.discard(item.nodeid)
    selector.deselected_tests.intersection_update(permitted)
    testmon_config = getattr(config, "testmon_config", None)
    if not getattr(testmon_config, "select", False):
        selector.deselected_tests.clear()
    worker = getattr(config, "workerinput", {}).get("workerid", "local")
    Path(control).with_suffix(f".{worker}.selection").write_text(
        json.dumps(
            {
                "collected": [item.nodeid for item in items],
                "reused": [
                    item.nodeid for item in items if item.nodeid in selector.deselected_tests
                ],
            }
        )
    )


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any, error: Any) -> None:
    """A replacement worker must not hide a crash from the evidence owner."""
    if error and (plan := os.getenv("FORGE_TESTMON_PLAN")):
        Path(plan).with_suffix(".crash").touch()
