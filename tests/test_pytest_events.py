"""Check concise pytest reports without running or hanging a test suite."""

import json
from pathlib import Path

from forge_ci.pytest_events import failure_details


def test_lists_failures_without_reporting_successful_tests(tmp_path: Path) -> None:
    events = tmp_path / "events.jsonl"
    records = [
        ("start", "test_sample.py::test_ok"),
        ("finish", "test_sample.py::test_ok"),
        ("start", "test_sample.py::test_bad"),
        ("fail", "test_sample.py::test_bad (call)"),
        ("finish", "test_sample.py::test_bad"),
    ]
    events.write_text("".join(json.dumps(record) + "\n" for record in records))
    assert failure_details(events) == [
        "Pytest failures:",
        "  test_sample.py::test_bad (call)",
    ]


def test_timeout_before_a_test_starts(tmp_path: Path) -> None:
    details = failure_details(tmp_path / "missing.jsonl", timed_out_after=300)
    assert details == [
        "Pytest exceeded 300 seconds. Forge CI stopped the suite.",
        "Pytest did not report starting a test before the timeout.",
    ]
