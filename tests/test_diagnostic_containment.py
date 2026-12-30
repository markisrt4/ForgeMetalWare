"""Regression coverage for the shared compact report and sampler."""

import os
import sys
from io import BytesIO
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest

from forge_core import clipboard, monitor
from forge_core.clipboard_progress import qualification_report
from forge_core.live_report import LiveReport
from forge_core.terminal import tail


def parallel_session() -> bytes:
    """Model interleaved verbose scheduling, outcomes and worker failure output."""
    rows = [
        "=== test session starts ===",
        "created: 8/8 workers",
        "scheduling tests via LoadScheduling",
    ]
    for i in range(1300):
        node = f"tests/test_batch.py::TestBatch::test_ok[case {i}]"
        rows.extend(
            [
                node + " ",
                f"[gw{i % 8}] [ {100 * i // 1300}%] PASSED {node}",
                f'\x1eFORGE_TEST [{i}, 1301, 0, "{node}"]',
                'Forge live {"tree_rss_bytes": 65536}',
            ]
        )
    rows.extend(
        [
            "[gw2] [100%] FAILED tests/test_batch.py::test_bad",
            "[gw4] node down: Not properly terminated",
            "=== FAILURES ===",
            "Traceback (most recent call last):",
            '  File "tests/test_batch.py", line 31, in test_bad',
            "E   AssertionError: missing result",
            "=== short test summary info ===",
            "FAILED tests/test_batch.py::test_bad",
            'Forge pytest {"executed_calls": 1301, "worker_failures": 1}',
            "=== 1 failed, 1300 passed in 32.5s ===",
        ]
    )
    return ("\n".join(rows) + "\n").encode()


def test_parallel_compaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "failures")
    revision = "c" * 40
    git = Mock(
        side_effect=[
            Mock(returncode=0, stdout="release/0.12.9"),
            Mock(returncode=0, stdout=revision),
        ]
    )
    monkeypatch.setattr(clipboard.subprocess, "run", git)
    raw = b"Would reformat: example.py\nexample.py:42: error: Expected bytes\n" + parallel_session()
    log = BytesIO(raw)
    summary = "Overall result: FAILED"
    report = clipboard.quality_report(tmp_path, log, [("pytest", 0, len(raw))], summary, "full.log")
    assert log.getvalue() == raw
    assert revision.encode() in report and b"release/0.12.9" in report
    assert tmp_path.name.encode() in report and b"full.log" in report
    assert summary.encode() in report
    nested = qualification_report(
        b'FORGE_STAGE ["pytest","RUN",0]\n' + raw + b'FORGE_STAGE ["pytest","FAIL",33]\n'
    )
    for compact in (report, nested, clipboard.bounded_report(raw, 4096)):
        assert len(compact.splitlines()) < 32
        for noise in (b"test_ok", b"FORGE_TEST", b"Forge live", b"PASSED", b"scheduling tests"):
            assert noise not in compact
        for detail in (
            b"Would reformat",
            b"Expected bytes",
            b"test_bad",
            b"Traceback",
            b"AssertionError",
            b"node down",
            b"1300 passed",
            b"worker_failures",
        ):
            assert detail in compact


def test_dashboard_hides_protocol_and_progress(tmp_path: Path) -> None:
    data = (
        b"tests/test_batch.py::test_item \n[gw3] [ 10%] PASSED tests/test_batch.py::test_item\n"
        b'\x1eFORGE_TEST [1, 10, 0, "test_item"]\nForge live {"available_bytes": 42}\n'
        b"[gw3] node down: worker crashed\n"
    )
    path = tmp_path / "full.log"
    path.write_bytes(data)
    report = LiveReport(plain=True)
    for start in range(0, len(data), 13):
        report.capture_activity(data[start : start + 13])
    for lines in (tail(path, 10), report.recent_lines()):
        assert [line for line in lines if line] == ["[gw3] node down: worker crashed"]
    assert path.read_bytes() == data


def test_binary_capture_preserves_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(clipboard, "copy", Mock(return_value=True))
    monkeypatch.setattr(clipboard, "DiagnosticStore", Mock())
    command = "import os; os.write(1, bytes(range(256))); os.write(2, b'end'); raise SystemExit(9)"
    monkeypatch.setattr(sys, "argv", ["forge-clipboard", "--run", sys.executable, "-c", command])
    assert clipboard.main() == 9
    expected = bytes(range(256)) + b"end"
    assert capsysbinary.readouterr().out == expected
    assert next(tmp_path.glob("forge-command-*.log")).read_bytes() == expected


def test_optional_sampler_reports_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FORGE_TELEMETRY", raising=False)
    monkeypatch.setattr(monitor, "_session", monitor.SamplingSession())
    probe = Mock(side_effect=ModuleNotFoundError("forge_platform.performance"))
    monkeypatch.setattr(monitor, "performance_api", probe)
    messages = []
    for _ in range(3):
        sampler = monitor.StageMonitor(os.getpid())
        sampler.start()
        messages.append(sampler.finish())
    probe.assert_called_once()
    assert "forge-platform" in messages[0]
    assert messages[1:] == ["", ""]


def test_optional_sampler_available(monkeypatch: pytest.MonkeyPatch) -> None:
    api = ModuleType("forge_platform.performance")
    probe = Mock(return_value=api)
    monkeypatch.setattr(monitor, "performance_api", probe)
    session = monitor.SamplingSession()
    assert session.resolve() == (api, "")
    assert session.resolve() == (api, "")
    probe.assert_called_once()


def test_sampler_preserves_stage_attribution(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import dataclass

    from forge_core.live_report import StageEvent

    @dataclass
    class Report:
        schema_version: int = 1
        count: int = 2

    def missing_distribution(name: str) -> None:
        raise monitor.PackageNotFoundError(name)

    monkeypatch.setattr(monitor, "distribution", missing_distribution)
    api = Mock()
    api.sample_periodically.return_value = Report()
    monkeypatch.setattr(monitor, "_session", monitor.SamplingSession())
    monkeypatch.setattr(monitor, "performance_api", lambda: api)
    monkeypatch.setenv("FORGE_TELEMETRY", "1")
    display = LiveReport(plain=True)
    display.stage(StageEvent("pytest", "RUN"))
    sampler = monitor.StageMonitor(os.getpid(), emit=display.performance)
    sampler.start()
    display.performance(sampler.finish())
    assert sampler.cancel.is_set()
    assert display.performance_records == [
        {
            "stage": "pytest",
            "report": {
                "schema_version": 1,
                "count": 2,
                "provenance": {"backend": "forge-platform"},
            },
        }
    ]
