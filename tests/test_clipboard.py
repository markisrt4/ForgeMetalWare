"""Test clipboard selection without a graphical session."""

import os
import socket
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

from forge_ci.clipboard import (
    MAX_RELAY_BYTES,
    clipboard_command,
    copy,
    probe_relay,
    relay,
    remove_owned_socket,
    summarize,
)


class ClipboardTest(unittest.TestCase):
    def test_platforms(self) -> None:
        cases = [
            ("android", {}, ["termux-clipboard-set"]),
            ("linux", {"WAYLAND_DISPLAY": "wayland-0"}, ["wl-copy"]),
            ("linux", {"DISPLAY": ":0"}, ["xclip", "-selection", "clipboard"]),
            ("darwin", {}, ["pbcopy"]),
            ("win32", {}, ["clip.exe"]),
            ("linux", {"WSL_DISTRO_NAME": "Ubuntu"}, ["clip.exe"]),
            ("linux", {}, None),
        ]
        for platform, environment, expected in cases:
            with (
                self.subTest(platform=platform, environment=environment),
                patch.dict(os.environ, environment, clear=True),
                patch("forge_ci.clipboard.sys.platform", platform),
                patch("forge_ci.clipboard.shutil.which", side_effect=lambda name: name),
            ):
                self.assertEqual(clipboard_command(), expected)

    def test_unavailable(self) -> None:
        with (
            patch("forge_ci.clipboard.clipboard_command", return_value=None),
            patch.dict(os.environ, {}, clear=True),
        ):
            self.assertFalse(copy(b"log"))

    def test_ssh_fallback(self) -> None:
        with (
            patch("forge_ci.clipboard.clipboard_command", return_value=None),
            patch.dict(os.environ, {"SSH_CONNECTION": "test"}, clear=True),
            patch("builtins.open", mock_open()) as terminal,
        ):
            self.assertTrue(copy(b"log"))
            terminal.assert_called_once_with("/dev/tty", "wb")
            terminal().write.assert_called_once_with(b"\x1b]52;c;bG9n\x07")


def test_success_summary() -> None:
    log = (
        b"=== test session starts ===\n"
        b"platform linux -- Python 3.13\n"
        b"collected 2 items\n"
        b"tests/test_one.py . [ 50%]\n"
        b"tests/test_two.py::test_two PASSED [100%]\n"
        b"=== 2 passed in 0.12s ===\n"
        b"PASS: Unit tests\n"
    )
    assert summarize(log) == b"=== 2 passed in 0.12s ===\nPASS: Unit tests\n"


def test_failure_summary_preserves_traceback() -> None:
    log = (
        b"=== test session starts ===\n"
        b"collected 2 items\n"
        b"tests/test_one.py . [ 50%]\n"
        b"tests/test_two.py F [100%]\n"
        b"=== FAILURES ===\n"
        b">       assert False\n"
        b"E       AssertionError\n"
        b"FAILED tests/test_two.py::test_two\n"
        b"=== 1 failed, 1 passed in 0.12s ===\n"
    )
    assert summarize(log) == log.replace(
        b"=== test session starts ===\ncollected 2 items\ntests/test_one.py . [ 50%]\n",
        b"",
    )


def test_incomplete_and_non_test_output() -> None:
    for log in (
        b"=== test session starts ===\ncollected 2 items\n",
        b"error: missing dependency\n",
        b"\xff",
    ):
        assert summarize(log) == log


def test_multiple_sessions() -> None:
    session = (
        b"=== test session starts ===\ntests/test_one.py . [100%]\n=== 1 passed in 0.12s ===\n"
    )
    assert summarize(session + session) == b"=== 1 passed in 0.12s ===\n" * 2


def test_relay_requires_acknowledgment() -> None:
    with patch("forge_ci.clipboard.socket.socket") as factory:
        client = factory.return_value.__enter__.return_value
        client.recv.return_value = b"1"
        assert relay(b"log", "/relay.sock")
        client.shutdown.assert_called_once_with(socket.SHUT_WR)
        client.recv.return_value = b"0"
        assert not relay(b"log", "/relay.sock")
        client.recv.return_value = b""
        assert not relay(b"log", "/relay.sock")


def test_relay_limit() -> None:
    with patch("forge_ci.clipboard.socket.socket") as factory:
        assert not relay(b"x" * (MAX_RELAY_BYTES + 1), "/relay.sock")
        factory.assert_not_called()


def test_configured_relay() -> None:
    with (
        patch("forge_ci.clipboard.clipboard_command", return_value=None),
        patch.dict(os.environ, {"FORGE_CLIPBOARD_SOCKET": "/relay.sock"}, clear=True),
        patch("forge_ci.clipboard.relay", return_value=True) as send,
    ):
        assert copy(b"log")
        send.assert_called_once_with(b"log", "/relay.sock")


def test_hosted_success_step_filter() -> None:
    log = (
        "=== test session starts ===\n"
        "=== 1 passed in 0.12s ===\n"
        "  ✓ Run actions/checkout@v6\n"
        "  X Run failing command\n"
    ).encode()
    assert summarize(log) == (b"=== 1 passed in 0.12s ===\n  X Run failing command\n")


def test_probe_uses_empty_request() -> None:
    with patch("forge_ci.clipboard.relay", return_value=True) as send:
        assert probe_relay("/relay.sock")
        send.assert_called_once_with(b"", "/relay.sock")


def test_cleanup_preserves_replacement(tmp_path: Path) -> None:
    path = tmp_path / "relay.sock"
    path.touch()
    identity = path.stat()
    path.rename(tmp_path / "old")
    path.touch()
    remove_owned_socket(path, identity)
    assert path.exists()


def test_cleanup_removes_owned_path(tmp_path: Path) -> None:
    path = tmp_path / "relay.sock"
    path.touch()
    remove_owned_socket(path, path.stat())
    assert not path.exists()


def test_verified_relay_acknowledgments() -> None:
    with patch("forge_ci.clipboard.socket.socket") as factory:
        client = factory.return_value.__enter__.return_value
        for response, expected in (
            ([b"1", b"V"], True),
            ([b"1", b""], False),
            ([b"1", b"0"], False),
            ([b"0"], False),
        ):
            client.recv.side_effect = response
            assert relay(b"log", "/relay.sock", verify=True) is expected


def test_verified_copy_routes_to_relay() -> None:
    with (
        patch("forge_ci.clipboard.clipboard_command", return_value=None),
        patch.dict(os.environ, {"FORGE_CLIPBOARD_SOCKET": "/relay.sock"}, clear=True),
        patch("forge_ci.clipboard.relay", return_value=True) as send,
    ):
        assert copy(b"log", verify=True)
        send.assert_called_once_with(b"log", "/relay.sock", verify=True)


def test_verified_copy_refuses_unconfirmed_osc52() -> None:
    with (
        patch("forge_ci.clipboard.clipboard_command", return_value=None),
        patch.dict(os.environ, {"SSH_CONNECTION": "test"}, clear=True),
        patch("builtins.open", mock_open()) as terminal,
    ):
        assert not copy(b"log", verify=True)
        terminal.assert_not_called()


def test_readback_capability_probe() -> None:
    with patch("forge_ci.clipboard.socket.socket") as factory:
        client = factory.return_value.__enter__.return_value
        client.recv.side_effect = [b"1", b"V"]
        assert relay(b"", "/relay.sock", verify=True)
        client.sendall.assert_called_once_with(b"")


def test_verified_large_payload_preserves_bytes() -> None:
    payload = b"0123456789abcdef\n" * 4096
    with patch("forge_ci.clipboard.socket.socket") as factory:
        client = factory.return_value.__enter__.return_value
        client.recv.side_effect = [b"1", b"V"]
        assert relay(payload, "/relay.sock", verify=True)
        client.sendall.assert_called_once_with(payload)


def test_quality_report_excludes_successful_stages(tmp_path: Path) -> None:
    from io import BytesIO

    from forge_ci.clipboard import quality_report

    successful = b"successful build chatter\n"
    failure = b"ruff failed: invalid selector\n"
    log = BytesIO(successful + failure)
    report = quality_report(
        tmp_path,
        log,
        [(len(successful), len(successful) + len(failure))],
        "Overall result: FAILED",
        "quality.log",
    )
    assert failure in report
    assert successful not in report
    assert b"Overall result: FAILED" in report
    assert b"Diagnostic log: quality.log" in report


def test_full_report_preserves_diagnostics_once(tmp_path, monkeypatch):
    from io import BytesIO

    from forge_ci.clipboard import quality_report

    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "full")
    summary = "Overall result: FAILED"
    log = BytesIO(b"failed assertion\n" + summary.encode() + b"\n")
    report = quality_report(tmp_path, log, [], summary, None)
    assert report.count(summary.encode()) == 1
    assert b"failed assertion" in report


def test_retained_failure_survives_both_limits(tmp_path, monkeypatch):
    from forge_ci.clipboard import bounded_report
    from forge_core.diagnostic_store import DiagnosticStore

    monkeypatch.setenv("FORGE_CLIPBOARD_MAX_BYTES", "1024")
    store = DiagnosticStore(tmp_path)
    noise = "building café\n".encode() * 12000
    header = b"Commit: abc123\nDiagnostic log: /tmp/run.log\nOverall result: FAILED\n"
    trace = b'Traceback (most recent call last):\n  File "task.py", line 4\nValueError: bad id\n'
    store.append(header + noise + trace + noise)
    retained = store.render(last=True)
    result = bounded_report(retained)
    assert len(result) <= 1024 < len(retained)
    assert header in result and trace in result
    assert "lines omitted" in result.decode()
    assert store.render(last=True) == retained


def test_json_budget_counts_escaped_records(tmp_path, monkeypatch, capsysbinary):
    import json

    from forge_ci.clipboard import main
    from forge_core.diagnostic_store import DiagnosticStore

    store = DiagnosticStore(tmp_path)
    for index in range(12):
        store.append(f"Overall result: PASSED\n{index}\n".encode() + b"x" * 500)
    store.append('Overall result: FAILED\nERROR: "café"\n'.encode() + b"\\" * 3000)
    monkeypatch.setattr("sys.argv", ["forge-clipboard", "--json", "--max-bytes", "1024"])
    monkeypatch.chdir(tmp_path)
    assert main() == 0
    output = capsysbinary.readouterr().out
    assert len(output) <= 1024
    assert output.startswith(b'{"branch":')
    result = json.loads(output)
    assert result["truncated"]
    assert result["omitted"]["reports"] == 13 - len(result["reports"])
    assert 'ERROR: "café"' in result["reports"][-1]


def test_summary_limit_and_full_recovery(tmp_path, monkeypatch, capsysbinary):
    from forge_ci.clipboard import main

    path = tmp_path / "build.log"
    original = b"progress\n" * 500 + b"foo.cpp:42: error: missing symbol\n"
    path.write_bytes(original)
    argv = ["forge-clipboard", "--summary", "--max-bytes", "1024", str(path)]
    monkeypatch.setattr("sys.argv", argv)
    assert main() == 0
    report = capsysbinary.readouterr().out
    assert len(report) <= 1024
    assert b"missing symbol" in report and b"bytes omitted" in report
    monkeypatch.setattr("sys.argv", [*argv, "--full"])
    assert main() == 0
    assert capsysbinary.readouterr().out == original == path.read_bytes()


def test_compact_verbose_pytest_preserves_failures() -> None:
    """Remove successful progress without hiding failed tests or assertion text."""
    from forge_core.clipboard_progress import compact_pytest

    log = (
        b"+ python -m pytest -vv -n 2\n"
        b"[gw0] [ 10%] PASSED tests/test_a.py::test_ok\n"
        b"[gw0] [ 20%] SUBPASSED(x=1) tests/test_a.py::test_ok\n"
        b"[gw1] [ 30%] FAILED tests/test_a.py::test_bad\n"
        b"tests/test_a.py::test_serial FAILED [ 40%]\n"
        b"=== FAILURES ===\n"
        b"[gw0] [ 10%] PASSED assertion text\n"
    )
    assert compact_pytest(log) == (
        b"+ python -m pytest -vv -n 2\n"
        b"[gw1] [ 30%] FAILED tests/test_a.py::test_bad\n"
        b"tests/test_a.py::test_serial FAILED [ 40%]\n"
        b"=== FAILURES ===\n"
        b"[gw0] [ 10%] PASSED assertion text\n"
    )


def test_summary_omits_structured_progress() -> None:
    from forge_core.clipboard import summarize

    log = b'\x1eFORGE_TEST [1, 2, 0, "test_one"]\nImportError: missing dependency\n'
    result = summarize(log)
    assert b"FORGE_TEST" not in result
    assert b"ImportError: missing dependency" in result


def test_run_capture_preserves_exit_and_output(tmp_path, monkeypatch, capsysbinary):
    """Capture both streams and preserve command failure despite clipboard failure."""
    import sys

    from forge_core.clipboard import main
    from forge_core.diagnostic_store import DiagnosticStore

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(
        "sys.argv",
        [
            "forge-clipboard",
            "--repo",
            str(tmp_path),
            "--run",
            sys.executable,
            "-c",
            "import sys; print(sys.argv[1]); print('error', file=sys.stderr); sys.exit(7)",
            "literal ; argument",
        ],
    )
    with patch("forge_core.clipboard.copy", return_value=False) as deliver:
        assert main() == 7
    captured = capsysbinary.readouterr()
    assert b"literal ; argument" in captured.out
    assert b"error" in captured.out
    assert b"Clipboard unavailable" in captured.err
    log = next(tmp_path.glob("forge-command-*.log"))
    assert log.read_bytes() == captured.out
    assert b"Command exit: 7" in DiagnosticStore(tmp_path).render(last=True)
    deliver.assert_called_once()


def test_run_capture_missing_command(tmp_path, monkeypatch):
    """Retain a missing executable diagnostic and return exit 127."""
    from forge_core.clipboard import main

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(
        "sys.argv",
        ["forge-clipboard", "--repo", str(tmp_path), "--run", str(tmp_path / "missing")],
    )
    with patch("forge_core.clipboard.copy", return_value=False):
        assert main() == 127
