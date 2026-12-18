"""Tests for developer GitHub utilities without remote side effects."""

from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci import github_tools


@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com/example-org/consumer.git",
        "git@github.com:example-org/consumer.git",
        "ssh://git@github.com/example-org/consumer",
    ],
)
def test_repository(origin: str, tmp_path: Path) -> None:
    with patch.object(github_tools, "capture", return_value=origin):
        assert github_tools.repository(tmp_path) == "example-org/consumer"


def test_reject_non_github_origin(tmp_path: Path) -> None:
    with (
        patch.object(github_tools, "capture", return_value="https://example.org/repo"),
        pytest.raises(ValueError, match="origin"),
    ):
        github_tools.repository(tmp_path)


def test_existing_pr(tmp_path: Path) -> None:
    with (
        patch.object(github_tools, "repository", return_value="owner/repo"),
        patch.object(
            github_tools,
            "capture",
            side_effect=[
                "feature/test",
                "master",
                "https://github.com/owner/repo/pull/1",
            ],
        ) as capture,
        patch.object(github_tools, "clipboard") as clipboard,
    ):
        assert github_tools.main(["--repo", str(tmp_path), "open-pr", "--no-browser"]) == 0
        assert capture.call_count == 3
        clipboard.assert_called_once_with("https://github.com/owner/repo/pull/1")


def test_remote_mismatch(tmp_path: Path) -> None:
    with (
        patch.object(github_tools, "repository", return_value="owner/repo"),
        patch.object(
            github_tools,
            "capture",
            side_effect=[
                "feature/test",
                "main",
                "",
                "abc refs/heads/feature/test",
                "def",
            ],
        ) as capture,
    ):
        assert github_tools.main(["--repo", str(tmp_path), "open-pr", "--no-browser"]) == 1
        assert capture.call_count == 5


def test_watch_status(tmp_path: Path) -> None:
    with patch.object(github_tools, "report_main", return_value=1) as call:
        assert (
            github_tools.main(
                [
                    "--repo",
                    str(tmp_path),
                    "watch-ci",
                    "123",
                    "--target-repo",
                    "owner/repo",
                ]
            )
            == 1
        )
        call.assert_called_once_with(
            ["--run", "123", "--target-repo", "owner/repo", "--watch", "--clipboard"]
        )


@pytest.mark.parametrize("event,code", [("pull_request", 0), ("pull_request_target", 1)])
def test_retest_is_bound_to_pull_request(tmp_path, event, code):
    import json

    sha = "a" * 40
    run = {
        "event": event,
        "status": "completed",
        "head_sha": sha,
        "head_branch": "feature",
        "head_repository": {"full_name": "owner/repo"},
        "pull_requests": [{"number": 4}],
    }
    with (
        patch.object(github_tools, "repository", return_value="owner/repo"),
        patch.object(
            github_tools,
            "capture",
            side_effect=[
                "feature",
                "main",
                "https://github.com/owner/repo/pull/4",
                sha,
                sha,
                json.dumps(run),
                "",
            ],
        ) as capture,
    ):
        assert github_tools.main(["--repo", str(tmp_path), "pr", "--retest", "23"]) == code
        assert capture.call_count == 7 - code


@pytest.mark.parametrize("checks", ["lint\tSUCCESS", "tests\tSKIPPED", ""])
def test_required_check_missing_or_skipped(tmp_path, checks):
    with (
        patch.object(github_tools, "repository", return_value="owner/repo"),
        patch.object(
            github_tools,
            "capture",
            side_effect=[
                "feature",
                "main",
                "https://github.com/owner/repo/pull/4",
                "abc",
                "abc",
                checks,
                "abc",
            ],
        ),
    ):
        assert (
            github_tools.main(
                ["--repo", str(tmp_path), "pr", "--status", "--require-check", "tests"]
            )
            == 1
        )
