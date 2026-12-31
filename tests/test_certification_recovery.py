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
        "created_at": "2026-12-27T00:00:00Z",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "path": ".github/workflows/package-release.yml",
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": PUBLISHED,
        "status": "completed",
    }
    provider.history.return_value = []
    provider.jobs.return_value = [
        {"name": "publish", "run_id": 42, "status": "completed", "conclusion": "success"}
    ]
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
    provider.jobs.return_value[0]["conclusion"] = "failure"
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


@pytest.mark.parametrize("conclusion", ["failure", "success", None])
def test_retry_requires_failed_matching_recovery(
    monkeypatch: pytest.MonkeyPatch, conclusion: str | None
) -> None:
    provider, args = setup_recovery()
    original = provider.run.return_value
    previous = {
        **original,
        "id": 43,
        "path": ".github/workflows/resume-release.yml",
        "head_sha": MAIN,
        "display_title": "Resume release / certification / 0.12.5 / 42 / initial / request",
        "conclusion": conclusion,
    }
    provider.run.side_effect = lambda number: original if number == 42 else previous
    args.retry_run = 43
    submit = Mock(return_value={"state": "pending", "run_id": None})
    monkeypatch.setattr("forge_release.certification_recovery.submit_workflow", submit)
    if conclusion == "failure":
        assert resume_certification(provider, args, {"distribution": REPO})["state"] == "pending"
        assert "retry_run=43" in submit.call_args.args[1].input
    else:
        with pytest.raises(ValueError, match="failed recovery"):
            resume_certification(provider, args, {"distribution": REPO})
        submit.assert_not_called()


@pytest.mark.parametrize(
    ("status", "conclusion", "message"),
    [
        ("in_progress", None, "already active"),
        ("completed", "success", "already succeeded"),
        ("completed", "failure", "latest failed recovery"),
    ],
)
def test_history_prevents_duplicate_recovery(
    monkeypatch: pytest.MonkeyPatch, status: str, conclusion: str | None, message: str
) -> None:
    provider, args = setup_recovery()
    provider.history.return_value = [
        {
            **provider.run.return_value,
            "id": 43,
            "path": ".github/workflows/resume-release.yml",
            "display_title": "Resume release / certification / 0.12.5 / 42 / initial / request",
            "status": status,
            "conclusion": conclusion,
        }
    ]
    submit = Mock()
    monkeypatch.setattr("forge_release.certification_recovery.submit_workflow", submit)
    with pytest.raises(ValueError, match=message):
        resume_certification(provider, args, {"distribution": REPO})
    submit.assert_not_called()
