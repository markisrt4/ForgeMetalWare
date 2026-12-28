"""Regression tests for real-world workflow reporting failures."""

from unittest.mock import Mock

from forge_ci import clipboard
from forge_ci.run_report import failed_diagnostics


def test_nested_validation_never_reaches_clipboard(monkeypatch):
    """Nested tests must not overwrite the developer clipboard."""
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "nested validation")
    backend = Mock()
    monkeypatch.setattr(clipboard, "clipboard_command", backend)
    assert not clipboard.copy(b"nested failure")
    assert not clipboard.copy_native(b"nested failure")
    backend.assert_not_called()


def test_explicit_clipboard_disable(monkeypatch):
    """Disable delivery even outside pytest."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("FORGE_CLIPBOARD_DISABLED", "1")
    backend = Mock()
    monkeypatch.setattr(clipboard, "clipboard_command", backend)
    assert not clipboard.copy(b"diagnostics")
    backend.assert_not_called()


def test_failed_step_context_preserves_module_size():
    """Module-size diagnostics need not contain error keywords."""
    result = failed_diagnostics(
        "/source/application.py: 511 lines (limit 500)\n"
        "##[error]Process completed with exit code 1."
    )
    assert any("511 lines" in line for line in result)


def test_report_ignores_successful_test_and_echoed_error():
    """Do not mistake test names or shell source for actual failures."""
    result = failed_diagnostics(
        "test_error PASSED [ 82%]\n"
        'echo "::error::not a real failure"\n'
        "FAILED test_actual.py::test_failure"
    )
    assert result == ["FAILED test_actual.py::test_failure"]


def test_successful_build_summary_preserves_warning():
    """Keep build outcome and warnings, not routine packaging chatter."""
    data = (
        b"+ python -m build\n"
        b"copying module.py\n"
        b"warning: missing metadata\n"
        b"Successfully built package.whl\n"
        b"Stage completed: exit 0 (1.00s)\n"
    )
    result = clipboard.summarize(data)
    assert b"copying module.py" not in result
    assert b"warning: missing metadata" in result
    assert b"Successfully built package.whl" in result


def test_failed_build_preserves_output():
    """Do not condense failed or incomplete builds."""
    data = b"+ python -m build\ncopying module.py\nStage completed: exit 1 (1.00s)\n"
    assert clipboard.summarize(data) == data


def test_clipboard_readback_detects_truncation(monkeypatch):
    """Verify exact payload bytes rather than subprocess status alone."""
    monkeypatch.setattr(clipboard.shutil, "which", lambda _: "reader")
    result = Mock(returncode=0, stdout=b"complete payload")
    monkeypatch.setattr(clipboard.subprocess, "run", Mock(return_value=result))
    assert clipboard.verify_termux(b"complete payload")
    assert not clipboard.verify_termux(b"complete payload with more data")
    result.returncode = 1
    assert not clipboard.verify_termux(b"complete payload")


def test_formatter_diagnostics_preserve_source_indentation() -> None:
    """Retain source locations and context even without error keywords."""
    result = failed_diagnostics(
        "unformatted: File would be reformatted\n"
        " --> example.py:10:1\n"
        "    10 +\n"
        "1 file would be reformatted\n"
    )
    assert " --> example.py:10:1" in result
    assert "    10 +" in result


def test_timestamp_removal_preserves_diagnostic_indentation() -> None:
    """Remove the hosted timestamp separator, not the diagnostic indentation."""
    result = failed_diagnostics(
        "2026-12-28T01:07:56.2038525Z  --> example.py:10:1\n"
        "2026-12-28T01:07:56.2038525Z     10 +\n"
    )
    assert result == [" --> example.py:10:1", "    10 +"]
