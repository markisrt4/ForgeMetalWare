"""Exercise the same bounded transport and retention paths as local validation."""

from io import BytesIO
from pathlib import Path

import pytest

from forge_ci.aggregate import stage_name
from forge_ci.clipboard import bounded_report, quality_report
from forge_ci.clipboard_session import session, submit
from forge_core.diagnostic_store import DiagnosticStore
from forge_core.diagnostics import command_summary
from forge_core.executions import record
from forge_core.live_report import LiveReport


@pytest.mark.parametrize("mode", ["failures", "full"])
def test_termux_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """Ruff arguments and noisy output cannot crowd out later failures."""
    monkeypatch.setenv("FORGE_CLIPBOARD_MAX_BYTES", "1024")
    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", mode)
    monkeypatch.setattr("forge_core.clipboard.clipboard_command", lambda: ["termux-clipboard-set"])
    heading = b"+ /quality/bin/ruff format --check -- " + b"tests/test_error_handler.py " * 9000
    stages = [
        (
            "Ruff formatting",
            heading
            + b"\nWould reformat: forge_ci/check.py\n"
            + b"Would reformat: other.py\n" * 12000,
        ),
        (
            "Module size",
            b"+ python -m forge_ci.module_size\nsource/engine.py: 619 lines (limit 600)\n",
        ),
        (
            "pytest",
            b"+ python -m pytest -q\n"
            + b"repeated failure noise\n" * 5000
            + b"password=do-not-copy\nE   AssertionError: expected 7, got 8\nFAILED tests/test_api.py::test_value\n",
        ),
    ]
    log = BytesIO()
    ranges = []
    for name, body in stages:
        start = log.tell()
        log.write(body)
        ranges.append((name, start, log.tell()))
    original = log.getvalue()
    report = quality_report(tmp_path, log, ranges, "Overall result: FAILED", "quality.log")
    assert log.getvalue() == original
    assert heading in original
    assert b"arguments omitted" in report
    assert b"test_error_handler" not in report
    assert b"do-not-copy" not in report
    store = DiagnosticStore(tmp_path)
    store.append(report)
    assert (
        record(
            tmp_path,
            "python",
            [(name, "FAIL", 1.0, 1) for name, _ in stages],
            1,
            log,
            ranges,
            "quality",
        )
        == 1
    )
    assert log.getvalue() == original
    active = bounded_report(store.active())
    assert b"test_error_handler" not in active
    assert b"do-not-copy" not in active
    delivered: list[bytes] = []

    def send(data: bytes) -> bool:
        delivered.append(data)
        return True

    with session():
        submit(report, send)
    for data in (delivered[0], bounded_report(store.render(last=True)), active):
        assert len(data) <= 1024
        assert b"Would reformat: forge_ci/check.py" in data
        assert b"source/engine.py: 619 lines (limit 600)" in data
        assert b"FAILED tests/test_api.py::test_value" in data
        assert b"AssertionError: expected 7, got 8" in data
    assert b"Diagnostic log: quality.log" in delivered[0]


def test_live_heading() -> None:
    """Keep the tool recognizable without spilling targets into the activity panel."""
    args = ["/quality/bin/python", "-m", "pytest", *(["huge_targets.py"] * 500)]
    report = LiveReport(plain=True)
    report.capture_activity((command_summary("+ " + " ".join(args)) + "\n").encode())
    assert "python -m pytest" in report.recent_lines()[0]
    assert "huge_targets" not in report.recent_lines()[0]
    assert "huge_targets" not in stage_name(["custom", *args[3:]])
    assert command_summary("+ ruff check .") == "+ ruff check ."


@pytest.mark.parametrize(
    "finding",
    [
        "Would reformat: src/service.py",
        "src/service.py: 719 lines (limit 600)",
        "E   AssertionError: missing value",
    ],
)
def test_tui_failure_excerpt(finding: str) -> None:
    """The heading cannot replace the first actual diagnostic."""
    display = LiveReport(plain=True)
    display.capture_activity(b"+ ruff format error: ignored argument\n")
    display.capture_activity((finding + "\n").encode())
    assert display.error_excerpt == finding


def test_secret_before_compaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Redact the complete section before selecting any excerpts."""
    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "failures")
    token = b"ghp_" + b"x" * 32
    raw = (
        b"+ ruff check "
        + b"file.py " * 100
        + token
        + b"\nFAILED test_credentials.py::test_auth - "
        + token
        + b"\n"
    )
    report = quality_report(tmp_path, BytesIO(raw), [(0, len(raw))], "Overall result: FAILED", None)
    assert token not in report
    assert b"FAILED test_credentials.py::test_auth" in report
    assert b"[REDACTED TOKEN]" in report
