"""Consumer setup command boundaries."""

import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_ci import consumer
from forge_ci.command_dispatch import dispatch


@pytest.mark.parametrize(("option", "code"), [("--help", 0), ("--unknown", 2), ("extra", 2)])
def test_setup_arguments_before_io(tmp_path, monkeypatch, option, code):
    setup = Mock()
    monkeypatch.setattr(consumer, "setup", setup)
    with pytest.raises(SystemExit) as result:
        dispatch([f"--repo={tmp_path}", "consumer-setup", option])
    assert result.value.code == code
    setup.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_setup_diagnostics(tmp_path: Path, capsys, monkeypatch):
    args = ["--repo", str(tmp_path), "consumer-setup"]
    assert dispatch(args) == 1
    assert "forge-ci.toml" in capsys.readouterr().err
    (tmp_path / "forge-ci.toml").write_text("language = [")
    assert dispatch(args) == 1
    assert "forge-ci.toml" in capsys.readouterr().err
    (tmp_path / "forge-ci.toml").write_text('language="c"\n[consumer]\nsetup=[["hook","secret"]]')
    error = subprocess.CalledProcessError(7, ["hook", "secret"])
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=error))
    assert dispatch(args) == 1
    diagnostic = capsys.readouterr().err
    assert "exited 7" in diagnostic and "secret" not in diagnostic
