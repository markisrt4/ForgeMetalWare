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
        b"=== test session starts ===\n"
        b"tests/test_one.py . [100%]\n"
        b"=== 1 passed in 0.12s ===\n"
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
