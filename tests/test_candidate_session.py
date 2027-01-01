"""Exercise version preparation within a unified release session."""

import argparse
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_release import session
from forge_release.operations import ApprovalRequired


@pytest.mark.parametrize("approved", [True, False])
def test_version_transition_continues_session(
    monkeypatch: pytest.MonkeyPatch, approved: bool
) -> None:
    """Bind continuation to the published revision only after explicit approval."""
    args = argparse.Namespace(
        profile="techforge",
        repository="example/project",
        version="0.12.13",
        branch="release/0.12.13",
        revision="a" * 40,
        approve=None,
        json=True,
    )
    initial = Mock(version="0.12.12", contract_source=session.BUILTIN)
    context = Mock(
        version="0.12.13",
        repository=args.repository,
        revision="b" * 40,
        profile_name=args.profile,
    )
    context.describe.return_value = {}
    monkeypatch.setattr(session, "repository_writer", lambda root: nullcontext(True))
    monkeypatch.setattr(session, "interactive", lambda request: True)
    monkeypatch.setattr(session, "dashboard_profile", lambda request, root: True)
    monkeypatch.setattr(session, "resolve", lambda *values: initial)
    challenge = ApprovalRequired("Review candidate", "candidate-token")
    challenge.plan = "Exact metadata changes"
    calls: list[str | None] = []

    def prepare(
        request: argparse.Namespace, root: Path, *, publish: bool = False
    ) -> dict[str, str]:
        assert publish
        assert request.action == "prepare-candidate"
        assert request.version == "0.12.13"
        calls.append(request.approve)
        if request.approve is None:
            raise challenge
        assert request.approve == challenge.token
        return {"branch": args.branch, "candidate_revision": context.revision}

    def discover(request: argparse.Namespace, root: Path, has_contract: bool) -> tuple:
        assert request.revision == context.revision
        assert request.branch == args.branch
        assert request.approve is None
        return context, {}

    monkeypatch.setattr(session, "prepare_candidate", prepare)
    monkeypatch.setattr(session, "command_policy", discover)
    monkeypatch.setattr(session, "latest", lambda *values, **options: {})
    monkeypatch.setattr(session, "record", Mock())
    monkeypatch.setattr(session.ReleaseStatus, "create", Mock())
    progress = Mock()
    progress.finish.return_value = {"state": "completed"}
    monkeypatch.setattr(session, "Progress", Mock(return_value=progress))
    continuation = Mock(return_value={"state": "completed"})
    monkeypatch.setattr(session, "_continue", continuation)
    reconcile = Mock(return_value=context)
    monkeypatch.setattr(session, "reconcile_environment", reconcile)
    execute = Mock()
    result = session.run_session(args, execute, lambda message: "y" if approved else "n")
    if approved:
        assert result == {"state": "completed"}
        assert calls == [None, challenge.token]
        reconcile.assert_called_once_with(Path.cwd(), context)
        continuation.assert_called_once()
        assert continuation.call_args.args[0].revision == context.revision
        assert continuation.call_args.args[3] is context
    else:
        assert result is None
        assert calls == [None]
        reconcile.assert_not_called()
        continuation.assert_not_called()


@pytest.mark.parametrize("stale", [True, False])
def test_candidate_environment_reconciliation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stale: bool
) -> None:
    """Reuse provisioning only when the candidate environment is stale."""
    bootstrap = tmp_path / "forge_ci/bootstrap.py"
    bootstrap.parent.mkdir()
    bootstrap.touch()
    context = Mock(contract_source=session.BUILTIN)
    resolve = Mock(return_value=context)
    monkeypatch.setattr(session, "resolve", resolve)
    python = tmp_path / ".venv-quality/bin/python"
    monkeypatch.setattr(session, "quality_python", lambda root: python)
    run = Mock(side_effect=[Mock(returncode=1), Mock(), Mock()] if stale else [Mock(returncode=0)])
    monkeypatch.setattr(session.subprocess, "run", run)
    assert session.reconcile_environment(tmp_path, context) is context
    assert run.call_count == (3 if stale else 1)
    context.recheck.assert_called_once_with(tmp_path)
    resolve.assert_called_once_with(tmp_path, context.override, context.repository)
    context.verify_files.assert_called_once_with(tmp_path)
    if stale:
        assert run.call_args_list[1].args[0][1:] == ["-m", "forge_ci.bootstrap"]
        assert run.call_args_list[2].kwargs["check"] is True
