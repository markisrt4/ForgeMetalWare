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


@pytest.mark.parametrize(
    ("language", "expected"),
    [("python", ["setup"]), ("mixed", ["setup", "doctor"]), ("cpp", ["setup-tools"])],
)
def test_shared_setup_sequence(tmp_path, monkeypatch, language, expected):
    (tmp_path / "forge-ci.toml").write_text(f'language="{language}"\n[consumer]\nextras=[]')
    monkeypatch.setenv("FORGE_PROJECT_PYTHON", "/project/bin/python")
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    assert consumer.setup(tmp_path) == 0
    commands = [call.args[0] for call in run.call_args_list]
    assert [command[4] for command in commands] == expected
    if language != "cpp":
        assert commands[0][-1] == "--no-extras"
    assert all(
        command[:4] == ["/project/bin/python", "-I", "-m", "forge_ci"] for command in commands
    )


def test_registry_and_policy_extras_are_both_verified(tmp_path, monkeypatch):
    registry = tmp_path / "repositories.toml"
    registry.write_text('schema_version=1\n[repositories.example]\nquality_extras=["api"]')
    (tmp_path / "forge-ci.toml").write_text('language="python"\n[consumer]\nextras=["dev"]')
    (tmp_path / "pyproject.toml").write_text("[project.optional-dependencies]\ndev=[]\napi=[]")
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    assert consumer.hosted_setup(tmp_path, registry, "example") == ("api", "dev")
    assert run.call_args.args[0][-4:] == ["--extra", "api", "--extra", "dev"]
    registry.write_text('schema_version=1\n[repositories.example]\nquality_extras=["missing"]')
    with pytest.raises(ValueError, match="Unknown registry extra"):
        consumer.hosted_setup(tmp_path, registry, "example")
    run.assert_called_once()


def test_configured_provision_and_hooks_requalify(tmp_path, monkeypatch):
    (tmp_path / "forge-ci.toml").write_text(
        'language="python"\n[consumer]\nsetup=[["custom"]]\n'
        '[consumer.provision]\nrequirements=["-r", "requirements.txt"]'
    )
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    assert consumer.setup(tmp_path) == 0
    commands = [call.args[0] for call in run.call_args_list]
    assert commands[0][-1] == "setup-tools"
    assert commands[1][3:] == ["forge_ci.provision", "--", "-r", "requirements.txt"]
    assert commands[2] == ["custom"]
    assert commands[3][-1] == "setup-tools"
    assert commands[4][-3:] == ["--record", "--project", "--no-extras"]


def test_native_hosted_without_manifest(tmp_path, monkeypatch):
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version=1\n[repositories.example]\n")
    (tmp_path / "forge-ci.toml").write_text('language="c"')
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    assert consumer.hosted_setup(tmp_path, registry, "example") is None
    run.assert_called_once()
    assert run.call_args.args[0][-1] == "setup-tools"


def test_shared_launcher_help_without_runtime(tmp_path, monkeypatch):
    from forge_ci import platform

    monkeypatch.chdir(tmp_path)
    snapshot = Mock()
    monkeypatch.setattr(platform, "snapshot", snapshot)
    with pytest.raises(SystemExit) as result:
        platform.launch("forge-ci", ["--repo", str(tmp_path), "consumer-setup", "-h"])
    assert result.value.code == 0
    snapshot.assert_not_called()


def test_explicit_testing_requirements_are_verified(monkeypatch):
    from forge_ci import verify_tools

    monkeypatch.setattr(verify_tools.metadata, "version", lambda name: "3.5")
    assert verify_tools.missing_requirements(["pytest-xdist>=3.6,<4"]) == ["pytest-xdist>=3.6,<4"]
    monkeypatch.setattr(verify_tools.metadata, "version", lambda name: "3.6")
    assert not verify_tools.missing_requirements(["pytest-xdist>=3.6,<4"])
