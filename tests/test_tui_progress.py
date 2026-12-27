"""Regression coverage for live progress and cancellation reporting."""

import pytest

from forge_ci.aggregate import validation_summary
from forge_core.live_layout import short_activity
from forge_core.live_report import LiveReport, StageEvent


@pytest.fixture
def report() -> LiveReport:
    """Create a renderer without opening an interactive terminal."""
    renderer = LiveReport(plain=True)
    renderer.stage(StageEvent("pytest", "RUN"))
    renderer.capture_activity(b"+ python -m pytest -q\n")
    return renderer


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (b"................ [ 10%]\n", 10),
        (b"tests/test_example.py ..... [ 50%]\n", 50),
        (b"tests/test_example.py::test_one PASSED [100%]\n", 100),
        (b"tests/test_example.py::test_one FAILED [ 75%]\n", 75),
        (b"\x1b[32m..... [ 42%]\x1b[0m\n", 42),
    ],
)
def test_reported_progress(report: LiveReport, output: bytes, expected: int) -> None:
    """Read percentages from recognized pytest progress lines."""
    report.capture_activity(output)
    assert report.pytest_percent == expected


def test_fragmented_percentage(report: LiveReport) -> None:
    """Handle percentages split across subprocess reads."""
    report.capture_activity(b"..... [ 4")
    assert report.pytest_percent is None
    report.capture_activity(b"2%]\n")
    assert report.pytest_percent == 42


def test_progress_does_not_regress(report: LiveReport) -> None:
    """Keep the highest valid reported percentage."""
    report.capture_activity(b"..... [ 70%]\n")
    report.capture_activity(b"..... [ 20%]\n")
    assert report.pytest_percent == 70


def test_ignore_unrelated_progress(report: LiveReport) -> None:
    """Ignore percentages unrelated to pytest execution."""
    report.capture_activity(b"Downloading dependency [ 99%]\n")
    assert report.pytest_percent is None


def test_ignore_invalid_percentage(report: LiveReport) -> None:
    """Reject percentages outside the supported range."""
    report.capture_activity(b"..... [101%]\n")
    assert report.pytest_percent is None


def test_reset_between_stages(report: LiveReport) -> None:
    """Prevent previous pytest progress leaking into later stages."""
    report.capture_activity(b"..... [100%]\n")
    report.stage(StageEvent("pytest", "PASS"))
    report.stage(StageEvent("Package build", "RUN"))
    assert report.pytest_percent is None


def test_cancellation_state(report: LiveReport) -> None:
    """Expose cancellation to the renderer."""
    report.cancel()
    assert report.cancelling


def test_cancellation_summary() -> None:
    """Report interruption independently of validation failures."""
    summary = validation_summary(
        [
            ("pytest", "CANCELLED", 2.0, 130),
            ("Package build", "SKIP", 0.0, None),
        ],
        130,
    )
    assert "Cancelled: 1" in summary
    assert "Failed: 0" in summary
    assert "Skipped: 1" in summary
    assert "Overall result: CANCELLED" in summary
    assert "Exit code: 130" in summary


def test_standard_activity_hides_arguments() -> None:
    """Keep verbose commands out of the standard dashboard."""
    command = "+ /usr/bin/python -m pytest tests/test_example.py"
    assert short_activity(command) == "+ python"
    assert short_activity(command, advanced=True) == (
        "+ python -m pytest tests/test_example.py"
    )
    assert short_activity("FAILED tests/test_example.py") == "FAILED tests/test_example.py"
