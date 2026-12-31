"""Exercise hosted operations with isolated state and mocked provider responses."""

import base64
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_release import cli
from forge_release.console import hosted, options
from forge_release.dashboard import Navigation
from forge_release.evidence import latest, record, require_local, tooling
from forge_release.operations import gate, submit_workflow
from forge_release.provider import GitHub, dispatch_inputs, request

SHA = "a" * 40
REPO = "example/platform"


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never contact real infrastructure or use the maintainer's session database."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError("unexpected command")))


@pytest.mark.parametrize("reason", ["HTTP 401", "rate limit exceeded"])
def test_hosted_failure(reason: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not replay mutations or expose provider diagnostics."""
    run = Mock(return_value=subprocess.CompletedProcess([], 1, b"", (reason + " private").encode()))
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(OSError) as failure:
        request("user", {"write": True})
    assert "private" not in str(failure.value)
    run.assert_called_once()


def test_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Discover workflow inputs from the definition at the selected commit."""
    source = b"on:\n  workflow_dispatch:\n    inputs:\n      mode:\n        type: choice\n        options: [fast, full]\n"
    api = Mock(
        side_effect=[
            {"workflows": [{"name": "CI"}]},
            {"content": base64.b64encode(source), "sha": SHA},
        ]
    )
    monkeypatch.setattr("forge_release.provider.request", api)
    provider = GitHub(REPO)
    assert provider.workflows() == [{"name": "CI"}]
    schema = provider.definition(".github/workflows/quality.yml", SHA)
    assert schema["dispatchable"]
    assert dispatch_inputs(schema["inputs"], {"mode": "full"}) == {"mode": "full"}
    with pytest.raises(ValueError):
        dispatch_inputs(schema["inputs"], {"mode": "unsafe"})
    with pytest.raises(ValueError):
        dispatch_inputs({"publish": {"type": "boolean"}}, {"publish": "true"})


def test_restart_and_approval() -> None:
    """Reconcile a receipt after restart without another submission."""
    provider = Mock()
    provider.identity.return_value = {"owner": {"id": 1}, "id": 2}
    provider.workflows.return_value = [{"path": ".github/workflows/test.yml", "state": "active"}]
    provider.definition.return_value = {"inputs": {}, "dispatchable": True, "definition_sha": SHA}
    provider.revision.return_value = SHA
    provider.dispatch.return_value = 42
    provider.runs.return_value = []
    args = options(
        [
            "dispatch",
            "--repository",
            REPO,
            "--workflow",
            "test.yml",
            "--branch",
            "main",
            "--revision",
            SHA,
        ]
    )
    with pytest.raises(ValueError, match="--approve") as challenge:
        submit_workflow(provider, args)
    provider.dispatch.assert_not_called()
    args.approve = str(challenge.value).split()[-1]
    assert submit_workflow(provider, args)["run_id"] == 42
    assert latest("watch", REPO)["runs"] == [42]
    submit_workflow(provider, args)
    provider.dispatch.assert_called_once()
    provider.run.return_value = {
        "id": 42,
        "repository": {"full_name": REPO},
        "head_sha": SHA,
        "status": "completed",
        "conclusion": "failure",
    }
    resume = options(["resume", "--repository", REPO, "--json"])
    assert hosted(provider, resume, {})["state"] == "failed"


def test_wrong_revision(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Reject successful results for another source or tooling identity."""
    provider = Mock()
    provider.run.return_value = {"head_sha": "b" * 40, "conclusion": "success"}
    with pytest.raises(ValueError):
        gate(provider, 1, REPO, SHA, "main", "test.yml")
    scope = f"{REPO}@{SHA}"
    environment = {"fingerprint": "test", "tools": {}}
    monkeypatch.setattr(
        "forge_release.evidence.environment_receipt", Mock(return_value=environment)
    )
    record(
        "validation",
        scope,
        {
            "revision": SHA,
            "repository": REPO,
            "tooling": tooling(),
            "state": "verified",
            "command": ["python"],
            "root": str(tmp_path),
            "environment": environment,
        },
    )
    # Legacy observations lack authenticated stage results.
    with pytest.raises(ValueError, match="untrusted"):
        require_local(REPO, SHA)
    record(
        "validation",
        scope,
        {"revision": SHA, "repository": REPO, "tooling": {}, "state": "verified"},
    )
    with pytest.raises(ValueError):
        require_local(REPO, SHA)


def test_cli_and_navigation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Preserve legacy scripting and keyboard navigation."""
    import sys

    handler = Mock(return_value=0)
    monkeypatch.setattr(cli, "release", handler)
    for action in ("plan", "verify", "publish", "recover"):
        args = ["forge-release", action, "0.12.2", "--repository", REPO]
        if action in ("verify", "publish"):
            args.extend(["--gate", "42"])
        monkeypatch.setattr(sys, "argv", args)
        assert cli.main() == 0
        assert handler.call_args.args[0].action == action
    assert handler.call_count == 4
    monkeypatch.setattr(sys, "argv", ["forge-release", "versions", "--json"])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["channels"] == {}
    navigation = Navigation()
    navigation.move("j")
    assert navigation.offset == 1
    navigation.move("l")
    assert (navigation.index, navigation.offset) == (1, 0)


def test_missing_or_damaged_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Require unique consumer evidence with a matching hosted archive digest."""
    from forge_release.ecosystem import verify_artifact

    provider = Mock()
    provider.run.return_value = {"run_attempt": 1}
    provider.artifacts.return_value = []
    with pytest.raises(ValueError, match="Missing"):
        verify_artifact(provider, 7, SHA, SHA)
    response = subprocess.CompletedProcess([], 0, b"tampered", b"")
    monkeypatch.setattr(subprocess, "run", Mock(return_value=response))
    with pytest.raises(ValueError, match="integrity"):
        GitHub(REPO).download(
            {"expired": False, "id": 1, "digest": "sha256:" + "0" * 64, "size_in_bytes": 8}
        )


@pytest.mark.parametrize("numbers", [["--run", "1"], ["--run", "1", "--run", "1"]])
def test_integration_requires_distinct_gates(
    numbers: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject incomplete or duplicated qualification before any branch mutation."""
    provider = Mock()
    monkeypatch.setattr("forge_release.hosted_console.require_local", Mock(return_value={}))
    args = options(
        ["integrate", "--repository", REPO, "--branch", "candidate", "--revision", SHA, *numbers]
    )
    policy = {
        "distribution": REPO,
        "policy": {
            "branch": "main",
            "qualification": ["self-quality.yml", "native-certification.yml"],
        },
    }
    with pytest.raises(ValueError, match="distinct"):
        hosted(provider, args, policy)
    provider.integrate.assert_not_called()


def test_integration_requires_every_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed second qualification must prevent integration."""
    provider = Mock()
    monkeypatch.setattr("forge_release.hosted_console.require_local", Mock(return_value={}))
    verify = Mock(side_effect=[{"id": 1}, ValueError("Native qualification failed")])
    monkeypatch.setattr("forge_release.hosted_console.gate", verify)
    args = options(
        [
            "integrate",
            "--repository",
            REPO,
            "--branch",
            "candidate",
            "--revision",
            SHA,
            "--run",
            "1",
            "--run",
            "2",
        ]
    )
    policy = {
        "distribution": REPO,
        "policy": {
            "branch": "main",
            "qualification": ["self-quality.yml", "native-certification.yml"],
        },
    }
    with pytest.raises(ValueError, match="Native qualification failed"):
        hosted(provider, args, policy)
    assert verify.call_count == 2
    provider.integrate.assert_not_called()


@pytest.mark.parametrize("code", [401, 403, 404])
def test_provider_access_finding(code: int, monkeypatch: pytest.MonkeyPatch) -> None:
    from forge_release.hosted_readiness import PrerequisiteError, inspecting

    response = subprocess.CompletedProcess([], 1, b"", f"HTTP {code} private".encode())
    monkeypatch.setattr(subprocess, "run", Mock(return_value=response))
    with pytest.raises(PrerequisiteError) as caught, inspecting("Variables"):
        request("example")
    assert caught.value.finding["state"] == ("unverifiable" if code == 404 else "inaccessible")
    assert "private" not in str(caught.value)


@pytest.mark.parametrize("write", [False, True])
def test_timeout_retry_boundary(write: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    call = Mock(
        side_effect=[
            subprocess.TimeoutExpired("gh", 30),
            subprocess.CompletedProcess([], 0, b'{"id": 42}', b""),
        ]
    )
    monkeypatch.setattr(subprocess, "run", call)
    monkeypatch.setattr("forge_release.provider.time.sleep", Mock())
    if write:
        with pytest.raises(OSError, match="timed out"):
            request("example", {"write": True})
        assert call.call_count == 1
    else:
        assert request("example") == {"id": 42}
        assert call.call_count == 2
