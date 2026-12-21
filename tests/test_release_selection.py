"""Exercise dashboard menus without a terminal or network."""

import argparse
from unittest.mock import Mock

import pytest

from forge_release import selection
from forge_release.console import options
from forge_release.dashboard import run_actions, run_command
from forge_release.operations import ApprovalRequired

SHA = "a" * 40


def test_target_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Switch ecosystem members and pin a remote branch without invoking git."""
    args = options(["dashboard", "--profile", "example", "--run", "9", "--workflow", "old"])
    args.branch, args.revision = "old", SHA
    monkeypatch.setattr("builtins.input", Mock(side_effect=["2", "1"]))
    selection.select_target(args, "p")
    assert args.repository == "example/application"
    assert not (args.run or args.workflow or args.branch or args.revision)
    provider = Mock()
    provider.branches.return_value = [{"name": "topic/new", "commit": {"sha": SHA}}]
    monkeypatch.setattr(selection, "GitHub", Mock(return_value=provider))
    provider.revision.return_value = SHA
    args.run, args.workflow = [7], "old.yml"
    selection.select_target(args, "b")
    provider.revision.assert_called_once_with("topic/new")
    assert (args.branch, args.revision) == ("topic/new", SHA)
    assert not (args.run or args.workflow)


@pytest.mark.parametrize("state", ["confirmed", "pending", "conflict"])
def test_dispatch_menu(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """Only watch confirmed submissions and leave managed inputs to the handler."""
    args = options(["dashboard", "--repo", "org/app", "--branch", "topic", "--revision", SHA])
    row = {
        "name": "Build",
        "state": "active",
        "dispatchable": True,
        "path": ".github/workflows/build.yml",
        "inputs": {
            "request_id": {},
            "expected_sha": {},
            "mode": {"type": "choice", "options": ["fast", "full"]},
            "debug": {"type": "boolean", "default": "false"},
        },
    }
    actions = []

    def execute(request: argparse.Namespace) -> dict[str, object]:
        actions.append(request.action)
        assert (request.repository, request.branch, request.revision) == ("org/app", "topic", SHA)
        if request.action == "workflows":
            return {"workflows": [dict(row, dispatchable=False), row]}
        if request.action == "dispatch":
            assert request.workflow == "build.yml"
            assert request.input == ["mode=fast"]
            if not request.approve:
                raise ApprovalRequired("review")
            assert request.approve == "approved"
            return {"state": state, "run_id": 42}
        assert request.run == [42]
        return {}

    monkeypatch.setattr(selection, "execute", execute)
    monkeypatch.setattr("builtins.input", Mock(side_effect=["1", "fast", "", "approved", "y", ""]))
    selection.dispatch_menu(args)
    assert actions == ["workflows", "dispatch", "dispatch"] + (
        ["watch"] if state == "confirmed" else []
    )
    assert args.run == ([42] if state == "confirmed" else [])


def test_contextual_run_actions() -> None:
    """Bind actions to the displayed run and exclude unsafe retries."""
    args = options(["dashboard", "--repo", "org/app", "--profile", "example"])
    row = {"id": 17, "status": "queued", "head_sha": SHA, "path": "build.yml"}
    assert "cancel" in run_actions(row)
    assert "rerun" not in run_actions(row)
    row.update(status="completed", conclusion="failure")
    assert "cancel" not in run_actions(row)
    command = options(run_command(args, row, "rerun"))
    assert (command.repository, command.profile, command.run, command.revision) == (
        "org/app",
        "example",
        [17],
        SHA,
    )
    for path in ("package-release.yml", "resume-release.yml"):
        with pytest.raises(ValueError, match="unavailable"):
            run_command(args, dict(row, path=path), "rerun")
