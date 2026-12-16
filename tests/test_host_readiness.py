"""Read-only host readiness regression tests."""

from forge_ci import environment_health


def test_optional_tools_do_not_block(monkeypatch, capsys):
    monkeypatch.setattr(
        environment_health.shutil,
        "which",
        lambda name: name if name in {"python", "git"} else None,
    )
    monkeypatch.setattr(environment_health, "clipboard_command", lambda: None)
    monkeypatch.delenv("FORGE_CLIPBOARD_SOCKET", raising=False)
    assert environment_health.host_readiness() == 0
    assert "Optional clipboard" in capsys.readouterr().out


def test_missing_required_tools_block(monkeypatch, capsys):
    monkeypatch.setattr(environment_health.shutil, "which", lambda _name: None)
    monkeypatch.setattr(environment_health, "clipboard_command", lambda: None)
    assert environment_health.host_readiness() == 1
    assert "Required host executable unavailable: python" in capsys.readouterr().out
