"""Regression coverage for automatic clipboard delivery."""

from forge_ci.clipboard import bounded_report, sanitize_report
from forge_ci.clipboard_session import session, submit


def test_nested_session_delivers_once(monkeypatch):
    monkeypatch.delenv("FORGE_CLIPBOARD_MODE", raising=False)
    reports = []

    def sender(data):
        reports.append(data)
        return True

    with session():
        submit(b"Python failure", sender)
        with session():
            submit(b"Native failure", sender)
            submit(b"Python failure", sender)
        assert not reports
    assert reports == [b"Python failure\n\nNative failure"]


def test_transport_failure_does_not_escape(monkeypatch):
    monkeypatch.delenv("FORGE_CLIPBOARD_MODE", raising=False)

    def sender(_data):
        raise OSError("unavailable")

    with session():
        submit(b"failure", sender)


def test_off_mode(monkeypatch):
    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "off")
    reports = []
    with session():
        submit(b"failure", reports.append)
    assert not reports


def test_truncation_and_redaction(monkeypatch):
    monkeypatch.setenv("FORGE_CLIPBOARD_MAX_BYTES", "1024")
    payload = sanitize_report(b"password=example-secret\n" + b"x" * 5000)
    result = bounded_report(payload)
    assert len(result) <= 1024
    assert b"example-secret" not in result
    assert b"truncated" in result


def test_sensitive_report_never_queued(monkeypatch):
    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "full")
    reports = []

    def sender(data):
        reports.append(data)
        return True

    with session():
        assert not submit(b"private audit finding", sender, sensitive=True)
        submit(b"public summary", sender)
    assert reports == [b"public summary"]


def test_delivery_status_after_flush(monkeypatch, capsys):
    """Report submission only after the transport returns success."""
    monkeypatch.delenv("FORGE_CLIPBOARD_MODE", raising=False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    with session():
        submit(b"summary", lambda _data: True)
        assert not capsys.readouterr().out
    assert "report submitted successfully" in capsys.readouterr().out


def test_failed_delivery_status(monkeypatch, capsys):
    """Never report successful submission for a failed transport."""
    monkeypatch.delenv("FORGE_CLIPBOARD_MODE", raising=False)
    with session():
        submit(b"summary", lambda _data: False)
    captured = capsys.readouterr()
    assert "successfully" not in captured.out
    assert "Clipboard unavailable" in captured.err
