"""Regression coverage for live progress and cancellation reporting."""

import pytest

from forge_ci.aggregate import validation_summary
from forge_core.clipboard_progress import plan_record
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


def test_streamed_plan(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Announce pending stages before any execution transitions."""
    monkeypatch.setenv("FORGE_STAGE_STREAM", "1")
    LiveReport(plain=True, stages=["lint", "pytest"])
    assert plan_record(capsys.readouterr().out.strip().encode()) == ["lint", "pytest"]
    assert plan_record(b'FORGE_PLAN ["lint", 1]') is None


def test_revalidation_plan() -> None:
    """Reset qualification stages without duplicating earlier maintenance."""
    report = LiveReport(plain=True)
    report.stage(StageEvent("Correction", "PASS"))
    report.plan(["lint", "pytest"])
    report.stage(StageEvent("lint", "PASS"))
    report.phase("Revalidation")
    report.plan(["lint", "pytest"])
    assert report.events == [
        StageEvent("Correction", "PASS"),
        StageEvent("lint", "WAIT"),
        StageEvent("pytest", "WAIT"),
    ]


def test_distributed_progress(report: LiveReport) -> None:
    """Track xdist results without counting partial or duplicate lines."""
    report.capture_activity(b"8 workers [100 items]\n")
    report.capture_activity(b"[gw3] [ 42%] PASSED tests/test_example.py::test_one")
    assert not report.pytest_completed
    report.capture_activity(b"\n")
    report.capture_activity(b"[gw3] [ 42%] PASSED tests/test_example.py::test_one\n")
    report.capture_activity(b"[gw2] [ 43%] FAILED tests/test_example.py::test_two\n")
    assert report.pytest_percent == 43
    assert report.pytest_workers == 8
    assert report.pytest_total == 100
    assert len(report.pytest_completed) == 2
    assert report.pytest_failed
    report.stage(StageEvent("Package build", "RUN"))
    assert report.pytest_total is None
    assert not report.pytest_completed


def test_unknown_completed_count(report: LiveReport) -> None:
    """Do not derive exact test counts from rounded percentages."""
    report.capture_activity(b"8 workers [101 items]\n")
    report.capture_activity(b".... [ 42%]\n")
    assert report.pytest_status() == "8 workers | 42% | 101 collected"


def test_structured_quiet_pytest_progress() -> None:
    report = LiveReport(plain=True, stages=["Pytest"])
    report.stage(StageEvent("Pytest", "RUN"))
    report.capture_activity(b"+ python -m pytest -n 8 -q\n")
    report.capture_activity(b'\x1eFORGE_TEST [3, 10, 0, "test_a.py::test_a"]\n')
    assert report.pytest_reported == 3
    assert report.pytest_percent == 30
    assert "3/10 tests" in report.pytest_status()
    report.capture_activity(b'\x1eFORGE_TEST [2, 10, 1, "test_a.py::test_b"]\n')
    assert report.pytest_reported == 3
    assert report.pytest_failed
    report.stage(StageEvent("Other", "RUN"))
    assert report.pytest_reported is None
