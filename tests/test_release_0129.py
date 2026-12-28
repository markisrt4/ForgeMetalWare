"""Regression coverage for terminal ownership and release recovery."""

import argparse
import os
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.terminal import enabled, tail
from forge_release import console, evidence, publication
from forge_release.operations import ApprovalRequired, approval

SHA = "a" * 40
REPO = "example/platform"


def test_transcript_view_is_literal_and_lossless(tmp_path: Path) -> None:
    log = tmp_path / "stage.log"
    data = b"old\nFORGE_STAGE [1,2,3]\n\x1b[2J[bold]output\rnext\n"
    log.write_bytes(data)
    assert tail(log, 2) == ["[bold]output", "next"]
    assert log.read_bytes() == data


def test_nested_owner_disables_display(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE_TERMINAL_OWNER", str(os.getpid()))
    assert not enabled()


def test_release_token_binds_target() -> None:
    args = argparse.Namespace(action="release", repository=REPO, approve=None)
    plan = dict(source="candidate", revision=SHA, target="main", target_revision="b" * 40,
                publish=True, version="0.12.9", qualification=["quality.yml"])
    with pytest.raises(ApprovalRequired) as challenge:
        approval(args, plan)
    assert "Synchronize consumer pins" in challenge.value.plan
    args.approve = challenge.value.token
    assert approval(args, plan) == args.approve
    with pytest.raises(ApprovalRequired):
        approval(args, dict(plan, target_revision="c" * 40))


@pytest.mark.parametrize("reply,expected", [("y", 0), ("", 1)])
def test_one_command_confirmation(
    monkeypatch: pytest.MonkeyPatch, reply: str, expected: int
) -> None:
    calls = []

    def execute(args: argparse.Namespace) -> dict[str, str]:
        calls.append(args.approve)
        approval(args, {"revision": SHA})
        return {"state": "verified"}

    monkeypatch.setattr(console, "execute", execute)
    monkeypatch.setattr("forge_core.terminal.enabled", lambda: True)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: reply)
    assert console.console(["release", "--repository", REPO]) == expected
    assert len(calls) == (2 if reply else 1)


def test_failed_revalidation_keeps_prior_record(monkeypatch: pytest.MonkeyPatch) -> None:
    record = Mock()
    monkeypatch.setattr(evidence, "record", record)
    monkeypatch.setattr(evidence, "checkout", lambda _: SHA)
    monkeypatch.setattr(evidence, "binding", lambda *_: {})
    assert evidence.qualify(Path.cwd(), REPO, lambda: 7, force=True) == 7
    assert all(call.args[0] == "validation-attempt" for call in record.call_args_list)
    assert record.call_args.args[2]["state"] == "failed"


def test_tag_recovery_never_dispatches(monkeypatch: pytest.MonkeyPatch) -> None:
    db = sqlite3.connect(":memory:")
    store = SQLiteExecutionStore(db)
    key = ExecutionKey("hosted-release", 1, 2, "0.12.9", "publish", SHA)
    token, _ = store.reserve(key)
    provider = Mock(repository=REPO)
    provider.identity.return_value = {"id": 2, "owner": {"id": 1}}
    provider.revision.return_value = SHA
    run = dict(id=42, repository={"id": 2}, head_repository={"id": 2},
               path=".github/workflows/package-release.yml", event="workflow_dispatch",
               head_sha=SHA, head_branch="main", display_title=f"Forge release / {token}")
    provider.runs.return_value = [run]
    provider.run.return_value = run
    monkeypatch.setattr(publication, "database", lambda: db)
    monkeypatch.setattr(publication, "monitor", Mock(return_value={"state": "pending"}))
    monkeypatch.setattr(publication, "record", Mock())
    result = publication.observe_publication(provider, SHA, "0.12.9", 30, True)
    assert (result["run_id"], result["request"]) == (42, token)
    provider.dispatch.assert_not_called()


def test_changed_tag_rejected() -> None:
    provider = Mock()
    provider.revision.return_value = "b" * 40
    with pytest.raises(ValueError, match="differs"):
        publication.observe_publication(provider, SHA, "0.12.9", 30, True)
    provider.dispatch.assert_not_called()
