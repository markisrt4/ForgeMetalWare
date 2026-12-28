"""Regression coverage for certification-only recovery."""

from argparse import Namespace
from unittest.mock import Mock

import pytest

from forge_release.certification_recovery import resume_certification
from forge_release.console import options
from forge_release.operations import ApprovalRequired
from forge_release.provider import failure_excerpt

REPO = "example/platform"
PUBLISHED = "a" * 40
MAIN = "b" * 40


def setup_recovery() -> tuple[Mock, Namespace]:
    """Provide an original completed package run and a newer recovery engine."""
    provider = Mock()
    provider.revision.side_effect = lambda ref: MAIN if ref == "main" else PUBLISHED
    provider.run.return_value = {
        "id": 42,
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "path": ".github/workflows/package-release.yml",
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": PUBLISHED,
        "status": "completed",
    }
    provider.jobs.return_value = [{"name": "publish", "conclusion": "success"}]
    args = options(
        [
            "resume-certification",
            "--repository",
            REPO,
            "--version",
            "0.12.5",
            "--run",
            "42",
            "--json",
        ]
    )
    return provider, args


def test_recovery_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, args = setup_recovery()
    submit = Mock(side_effect=ApprovalRequired("Review recovery"))
    monkeypatch.setattr("forge_release.certification_recovery.submit_workflow", submit)
    with pytest.raises(ApprovalRequired):
        resume_certification(provider, args, {"distribution": REPO})
    provider.dispatch.assert_not_called()
    assert submit.call_args.args[1].input == [
        "version=0.12.5",
        "certification_run_id=42",
        "certification_only=true",
    ]


@pytest.mark.parametrize("state", ["pending", "conflict", "confirmed"])
def test_recovery_outcome(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    provider, args = setup_recovery()
    monkeypatch.setattr(
        "forge_release.certification_recovery.submit_workflow",
        Mock(return_value={"state": state, "run_id": 43}),
    )
    monitor = Mock(return_value={"state": "failed"})
    monkeypatch.setattr("forge_release.certification_recovery.monitor", monitor)
    result = resume_certification(provider, args, {"distribution": REPO})
    assert result["publication"] == "succeeded"
    if state == "confirmed":
        assert result["certification"] == "failed"
        monitor.assert_called_once()
    else:
        assert result["state"] == state
        monitor.assert_not_called()


def test_recovery_rejects_unpublished_run(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, args = setup_recovery()
    provider.jobs.return_value = [{"name": "publish", "conclusion": "failure"}]
    submit = Mock()
    monkeypatch.setattr("forge_release.certification_recovery.submit_workflow", submit)
    with pytest.raises(ValueError, match="publication job"):
        resume_certification(provider, args, {"distribution": REPO})
    submit.assert_not_called()


def test_causal_failure_excerpt() -> None:
    logs = (
        "sha256:abcdef\n"
        "BuildBackendWarning: editable installation\n"
        "##[error]Process completed with exit code 1\n"
        "ModuleNotFoundError: No module named 'forge_ci_engine'\n"
        "libNavigationForge: validation outcome failure\n"
    )
    excerpt = failure_excerpt(logs)
    assert excerpt[0].startswith("ModuleNotFoundError:")
    assert any("libNavigationForge" in line for line in excerpt)
