"""Tests for the incremental mypy diagnostic comparator."""

import pytest

from forge_ci.mypy_compare import diagnostics


def test_line_shifts_do_not_change_diagnostics() -> None:
    summary = "\nFound 1 error in 1 file (checked 2 source files)\n"
    before = diagnostics("a.py:2: error: Bad type [arg-type]" + summary)
    after = diagnostics("a.py:8: error: Bad type [arg-type]" + summary)
    assert before == after


def test_new_diagnostic_detected_despite_reduction() -> None:
    before = diagnostics(
        "a.py:1: error: A\na.py:2: error: B\nFound 2 errors in 1 file (checked 2 source files)\n"
    )
    after = diagnostics("a.py:1: error: C\nFound 1 error in 1 file (checked 2 source files)\n")
    assert after - before


def test_incomplete_log_rejected() -> None:
    with pytest.raises(ValueError, match="Incomplete"):
        diagnostics("a.py:1: error: A\n")


def test_success_log() -> None:
    assert not diagnostics("Success: no issues found in 2 source files\n")
