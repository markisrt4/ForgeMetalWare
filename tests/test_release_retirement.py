"""Exercise all retirement writes against doubles only."""

import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_release import retirement
from forge_release.console import options
from forge_release.operations import ApprovalRequired
from forge_release.provider import GitHub

SHA = "a" * 40


@pytest.fixture
def candidate(monkeypatch):
    context = Mock(
        repository="team/sdk",
        revision=SHA,
        version="1.0.0",
        policy_fingerprint="policy",
        contract={"retirement": "after-certification"},
    )
    context.describe.return_value = {
        "cleanup": {"local": True, "remote": True},
        "target": "stable",
        "revision": SHA,
        "tag": "sdk-1",
    }
    provider = Mock()
    provider.identity.return_value = {"id": 1, "owner": {"id": 2}, "default_branch": "main"}
    provider.releases.return_value = [
        {"tag_name": "sdk-1", "id": 4, "draft": False, "published_at": "today"}
    ]
    provider.branch_revision.return_value = SHA
    provider.branches.return_value = [
        {"name": "candidate", "commit": {"sha": SHA}, "protected": False}
    ]
    cert = {
        "plan": {"source": "candidate", "source_eligible": True, "repository_id": 1, "owner_id": 2},
        "state": "verified",
        "run_id": 7,
        "binding": {"release_id": 4, "assets": [1]},
    }
    monkeypatch.setattr(retirement, "history", Mock(return_value=cert))
    monkeypatch.setattr(
        retirement,
        "latest",
        Mock(return_value={"tag_revision": SHA, "release_id": 4, "assets": [1]}),
    )
    monkeypatch.setattr(retirement, "tag_commit", Mock(return_value=SHA))
    monkeypatch.setattr(retirement, "checkout", Mock(return_value=SHA))
    monkeypatch.setattr(
        retirement,
        "git",
        Mock(side_effect=lambda root, cmd, *a, **kw: SHA if cmd == "show-ref" else ""),
    )
    monkeypatch.setattr(retirement.subprocess, "run", Mock())
    return context, provider, cert


def test_dry_run_and_exact_retirement(candidate):
    context, provider, _cert = candidate
    args = options(["retire"])
    assert retirement.retire(provider, context, args)["state"] == "dry-run"
    args.apply = True
    with pytest.raises(ApprovalRequired) as challenge:
        retirement.retire(provider, context, args)
    retirement.subprocess.run.assert_not_called()
    provider.guarded_ref.assert_not_called()
    args.approve = challenge.value.token
    retirement.retire(provider, context, args)
    provider.guarded_ref.assert_called_once_with("candidate", SHA, None)
    assert retirement.subprocess.run.call_args.args[0][-1] == SHA


@pytest.mark.parametrize(
    "risk",
    ["protected", "dirty", "worktree", "remote", "local", "default", "incomplete", "unmerged"],
)
def test_retirement_guards(candidate, risk, monkeypatch):
    context, provider, cert = candidate
    row = provider.branches.return_value[0]
    if risk == "protected":
        row["protected"] = True
    elif risk == "dirty":
        retirement.checkout.side_effect = ValueError("dirty")
    elif risk == "worktree":
        retirement.git.side_effect = None
        retirement.git.return_value = "branch refs/heads/candidate\0"
    elif risk == "remote":
        row["commit"]["sha"] = "b" * 40
    elif risk == "local":
        retirement.git.side_effect = lambda root, cmd, *a, **kw: (
            "b" * 40 if cmd == "show-ref" else ""
        )
    elif risk == "default":
        provider.identity.return_value["default_branch"] = "candidate"
    elif risk == "incomplete":
        cert["state"] = "pending"
    else:
        provider.branch_revision.return_value = "b" * 40
        monkeypatch.setattr(retirement, "request", Mock(return_value={"status": "diverged"}))
    result = retirement.automatic_cleanup(
        provider,
        context,
        options(["release", "--approve", "exact"]),
        {"certification": "verified", "state": "verified", "release_approval": "exact"},
    )
    assert result["state"] == "verified" and "maintenance_warning" in result
    provider.guarded_ref.assert_not_called()
    retirement.subprocess.run.assert_not_called()


@pytest.fixture
def guarded_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Use real Git for local destination queries and intercept every write."""
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    subprocess.run(["git", "init", "-q"], check=True)
    local = subprocess.run

    def invoke(command, **kwargs):
        if "push" in command or "merge-base" in command:
            return subprocess.CompletedProcess(command, 0)
        assert "config" in command or command[-4:-2] == ["ls-remote", "--get-url"]
        return local(command, **kwargs)

    run = Mock(side_effect=invoke)
    monkeypatch.setattr(subprocess, "run", run)
    return run


@pytest.mark.parametrize("deleting", [False, True])
def test_guarded_push_uses_exact_lease(
    monkeypatch: pytest.MonkeyPatch, deleting: bool, guarded_git: Mock
) -> None:
    """An update proves ancestry and both operations bind the prior SHA."""
    provider = GitHub("team/sdk")
    head = Mock(return_value=SHA)
    monkeypatch.setattr(provider, "branch_revision", head)
    run = guarded_git
    config = Path(".git/config")
    if deleting:
        with config.open("a") as stream:
            stream.write(
                '[url "ssh://example.invalid/"]\n pushInsteadOf = https://unrelated.invalid/\n'
            )
    original = config.read_bytes()
    revision = None if deleting else "c" * 40
    provider.guarded_ref("stable", SHA, revision)
    if not deleting:
        assert run.call_args_list[0].args[0][-3:] == ["--is-ancestor", SHA, revision]
    command = run.call_args.args[0]
    assert f"--force-with-lease=refs/heads/stable:{SHA}" in command
    assert command[-1] == (revision or "") + ":refs/heads/stable"
    assert "--force" not in command
    assert command[-2] == "https://github.com/team/sdk.git"
    assert command[:6] == [
        "git",
        "-c",
        "credential.helper=",
        "-c",
        "credential.helper=!gh auth git-credential",
        "push",
    ]
    assert config.read_bytes() == original
    run.reset_mock()
    head.return_value = "b" * 40
    with pytest.raises(ValueError, match="moved"):
        provider.guarded_ref("stable", SHA, revision)
    run.assert_not_called()


@pytest.mark.parametrize(
    "rule",
    [
        '[url "https://example.invalid/"]\n insteadOf = https://github.com/',
        '[url "ssh://example.invalid/"]\n pushInsteadOf = https://github.com/team/',
        '[remote "https://github.com/team/sdk.git"]\n pushurl = https://example.invalid/',
    ],
)
def test_guarded_push_rejects_redirection(
    monkeypatch: pytest.MonkeyPatch, guarded_git: Mock, rule: str
) -> None:
    provider = GitHub("team/sdk")
    monkeypatch.setattr(provider, "branch_revision", Mock(return_value=SHA))
    with Path(".git/config").open("a") as stream:
        stream.write(rule + "\n")
    with pytest.raises(ValueError, match="rewritten push destination"):
        provider.guarded_ref("main", SHA, "c" * 40)
    assert all("push" not in call.args[0] for call in guarded_git.call_args_list)


def test_guarded_push_fails_closed_on_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = GitHub("team/sdk")
    monkeypatch.setattr(provider, "branch_revision", Mock(return_value=SHA))
    run = Mock(
        side_effect=[
            subprocess.CompletedProcess([], 0, b"https://github.com/team/sdk.git\n"),
            subprocess.CompletedProcess([], 128, b"", b"configuration unavailable"),
        ]
    )
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError, match="Cannot verify"):
        provider.guarded_ref("stable", SHA, None)
    assert all("push" not in call.args[0] for call in run.call_args_list)


def test_remote_failure_preserves_local(candidate):
    context, provider, _cert = candidate
    provider.guarded_ref.side_effect = ValueError("remote moved")
    with pytest.raises(ValueError, match="remote moved"):
        retirement.retire(provider, context, options(["retire"]), automatic=True)
    retirement.subprocess.run.assert_not_called()


def test_partial_retirement_can_resume(candidate):
    context, provider, _cert = candidate
    retirement.subprocess.run.side_effect = OSError("local deletion failed")
    result = retirement.retire(provider, context, options(["retire"]), automatic=True)
    assert result["state"] == "partial"
    assert result["remote_deleted"] and not result["local_deleted"]
    provider.branches.return_value = []
    retirement.subprocess.run.side_effect = None
    result = retirement.retire(provider, context, options(["retire"]), automatic=True)
    assert result["state"] == "retired"
    provider.guarded_ref.assert_called_once()


def test_automatic_switch(candidate, monkeypatch):
    context, provider, _cert = candidate
    switched = False

    def query(root, cmd, *args, **kwargs):
        if cmd == "symbolic-ref":
            return "refs/heads/stable" if switched else "refs/heads/candidate"
        if cmd == "worktree":
            return "branch refs/heads/stable\0" if switched else "branch refs/heads/candidate\0"
        return SHA if cmd == "show-ref" else ""

    def run(command, **kwargs):
        nonlocal switched
        if command[1] == "switch":
            switched = True

    retirement.git.side_effect = query
    retirement.subprocess.run.side_effect = run
    monkeypatch.setattr(retirement, "resolve", Mock(return_value=context))
    result = retirement.retire(provider, context, options(["retire"]), automatic=True)
    assert switched and result["state"] == "retired"
    provider.guarded_ref.assert_called_once()
