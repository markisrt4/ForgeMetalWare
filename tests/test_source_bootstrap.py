"""Exercise source setup with real recovery and isolated provisioning commands."""

import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_ci import bootstrap, environment
from forge_core.diagnostic_store import DiagnosticStore


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a renamed checkout with an intact previous environment."""
    monkeypatch.delenv("FORGE_CI_PYTHON", raising=False)
    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "off")
    (tmp_path / "forge_ci").mkdir()
    (tmp_path / "forge_ci/bootstrap.py").touch()
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="forge-ci"\n[build-system]\nrequires=["setuptools>=77","wheel>=0.43"]\n'
    )
    python = environment.quality_python(tmp_path)
    python.parent.mkdir(parents=True)
    python.touch()
    (python.parent.parent / "pyvenv.cfg").write_text(
        "command = python -m venv /old/ForgeMetalWare/.venv-quality\n"
    )
    (python.parent / "original").write_text("preserve")
    return tmp_path


@pytest.mark.parametrize("fresh", [True, False])
@pytest.mark.parametrize("termux", [True, False])
@pytest.mark.parametrize("failure", [True, False])
def test_setup_relocation(
    source: Path, termux: bool, failure: bool, fresh: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hold previous contents through baseline verification, including on Termux."""
    monkeypatch.delenv("TERMUX_VERSION", raising=False)
    if termux:
        monkeypatch.setenv("TERMUX_VERSION", "test")
    python = environment.quality_python(source)
    directory = python.parent.parent
    if fresh:
        directory.rename(source / "unused")
    previous = source / ".venv-quality.setup.lock/previous/bin/original"
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> None:
        calls.append(command)
        if "venv" in command:
            python.parent.mkdir(parents=True)
            python.touch()
            (directory / "pyvenv.cfg").touch()
        if (
            "--require-baseline" in command
            and sum("--require-baseline" in call for call in calls) == 1
        ):
            if fresh:
                assert not previous.exists()
            else:
                assert previous.read_text() == "preserve"
            if failure:
                raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(environment, "report_relocation", Mock())
    monkeypatch.setattr(environment, "verify_interpreter", Mock())
    monkeypatch.setattr(bootstrap, "verify_interpreter", Mock())
    monkeypatch.setattr(subprocess, "run", run)

    def setup() -> None:
        if fresh:
            bootstrap.bootstrap(source)
            return
        assert (
            environment.qualify_environment(source, "setup-tools", ["setup-tools"], hosted=False)
            == 0
        )

    if failure:
        with pytest.raises(subprocess.CalledProcessError):
            setup()
        if fresh:
            assert not directory.exists()
        else:
            assert (python.parent / "original").read_text() == "preserve"
    else:
        setup()
        assert not (python.parent / "original").exists()
        assert not (source / ".venv-quality.setup.lock").exists()
        calls_before = len(calls)
        bootstrap.bootstrap(source)
        assert all("venv" not in command for command in calls[calls_before:])
    assert calls[1][-2:] == ["setuptools>=77", "wheel>=0.43"]
    assert "--editable" in calls[2] and "--no-build-isolation" in calls[2]
    assert all(command[0] == str(python) for command in calls[1:])
    assert all("--upgrade" not in command and "ruff" not in command for command in calls)


@pytest.mark.parametrize("file", ["pyvenv.cfg", "bin/activate", "bin/forge-clipboard"])
def test_diagnostics(source: Path, file: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read-only qualification reports paths through all pre-stage channels."""
    directory = source / ".venv-quality"
    stale = "/old/ForgeMetalWare/.venv-quality"
    if file != "pyvenv.cfg":
        (directory / "pyvenv.cfg").write_text("")
        (directory / file).write_text(
            f'VIRTUAL_ENV="{stale}"' if file.endswith("activate") else f"#!{stale}/bin/python"
        )
    renderer = Mock()
    monkeypatch.setattr("forge_core.live_report.LiveReport", Mock(return_value=renderer))
    submit = Mock()
    monkeypatch.setattr("forge_ci.clipboard_session.submit", submit)
    with pytest.raises(environment.RelocatedEnvironment) as failure:
        environment.qualify_environment(source, "validate", ["validate"], hosted=False)
    diagnostic = str(failure.value)
    for part in (stale, str(directory / file), str(directory), "python -m forge_ci.bootstrap"):
        assert part in diagnostic
    renderer.maintenance.assert_called_once_with(diagnostic)
    payload = submit.call_args.args[0]
    assert diagnostic.encode() in payload
    assert payload in DiagnosticStore(source).reports(last=True)
    log = Path(payload.decode().split("Diagnostic log: ")[-1].strip())
    assert diagnostic in log.read_text()
    log.unlink()
    assert (directory / "bin/original").exists()


def test_prerequisite_failure_stops_fresh_install(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing backend must stop before editing or qualifying a fresh installation."""
    python = environment.quality_python(source)
    directory = python.parent.parent
    directory.rename(source / "unrelated")
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> None:
        calls.append(command)
        if "venv" in command:
            python.parent.mkdir(parents=True)
            python.touch()
            (directory / "pyvenv.cfg").touch()
        else:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        bootstrap.bootstrap(source)
    assert len(calls) == 2
    assert calls[-1][-2:] == ["setuptools>=77", "wheel>=0.43"]
    assert not directory.exists()
    assert not (source / ".venv-quality.setup.lock").exists()


def test_local_launcher_ignores_host(source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    python = environment.quality_python(source)
    monkeypatch.setenv("FORGE_RUNTIME", "/stale")
    monkeypatch.setenv("PYTHONPATH", "/global")
    verify = Mock()
    monkeypatch.setattr(bootstrap, "verify_local", verify)
    if os.name == "posix":
        call = Mock(side_effect=SystemExit(7))
        monkeypatch.setattr(os, "execve", call)
        monkeypatch.chdir(source)
        with pytest.raises(SystemExit) as stopped:
            bootstrap.local_command(source, ["forge-release", "contract"])
        assert stopped.value.code == 7
        assert call.call_args.args[:2] == (
            str(python),
            [str(python), "-I", "-m", "forge_ci.release", "contract"],
        )
        env = call.call_args.args[2]
    else:
        call = Mock(return_value=7)
        monkeypatch.setattr(subprocess, "call", call)
        assert bootstrap.local_command(source, ["forge-release", "contract"]) == 7
        assert call.call_args.args[0] == [str(python), "-I", "-m", "forge_ci.release", "contract"]
        env = call.call_args.kwargs["env"]
    verify.assert_called_once()
    assert "FORGE_RUNTIME" not in env and "PYTHONPATH" not in env
    assert env["PATH"].split(":")[0] == str(python.parent)


def test_foreign_editable_rejected(source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from forge_ci import source_identity

    (source / "pyproject.toml").write_text('[project]\nname="forge-ci"\nversion="0.12.9"\n')
    monkeypatch.setattr(source_identity.sys, "prefix", str(source / ".venv-quality"))
    dist = Mock(version="0.12.9")
    dist.read_text.return_value = '{"url":"file:///foreign","dir_info":{"editable":true}}'
    monkeypatch.setattr(source_identity.metadata, "distribution", Mock(return_value=dist))
    with pytest.raises(ValueError, match="editable"):
        source_identity.verify_source(source)
