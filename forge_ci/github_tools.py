"""Shared developer-side GitHub operations."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from forge_ci.clipboard import copy
from forge_ci.run_report import main as report_main


def capture(root: Path, *args: str) -> str:
    """Run a command and return its standard output."""
    return subprocess.check_output(args, cwd=root, text=True).strip()


def repository(root: Path) -> str:
    """Resolve the GitHub repository from origin, not gh's implicit selection."""
    origin = capture(root, "git", "remote", "get-url", "origin")
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
        r"([\w.-]+/[\w.-]+?)(?:\.git)?/?",
        origin,
    )
    if not match:
        raise ValueError("origin must identify a GitHub repository")
    return match[1]


def clipboard(text: str) -> None:
    """Copy diagnostics or URLs without blocking indefinitely."""
    copy(text.encode())


def open_pr(root: Path, args: argparse.Namespace) -> int:
    """Find or create a PR without implicitly pushing a branch."""
    repo = repository(root)
    branch = capture(root, "git", "symbolic-ref", "--quiet", "--short", "HEAD")
    base = args.base or capture(
        root,
        "gh",
        "repo",
        "view",
        repo,
        "--json",
        "defaultBranchRef",
        "--jq",
        ".defaultBranchRef.name",
    )
    if not base or branch == base:
        raise ValueError("Source and target branches must differ")
    owner = repo.split("/")[0]
    url = capture(
        root,
        "gh",
        "pr",
        "list",
        "-R",
        repo,
        "--head",
        branch,
        "--base",
        base,
        "--state",
        "open",
        "--json",
        "url,headRepositoryOwner,isCrossRepository",
        "--jq",
        "[.[] | select(.isCrossRepository == false and "
        f'.headRepositoryOwner.login == "{owner}")] | .[0].url // empty',
    )
    if args.status or args.retest is not None:
        if not url:
            raise ValueError("No open PR for this branch")
        revision = capture(root, "git", "rev-parse", "HEAD")
        if (
            capture(
                root,
                "gh",
                "pr",
                "view",
                url,
                "--json",
                "headRefOid",
                "--jq",
                ".headRefOid",
            )
            != revision
        ):
            raise ValueError("PR head differs from local HEAD")
        if args.retest is not None:
            if args.retest < 1:
                raise ValueError("Expected a positive workflow run ID")
            run = json.loads(capture(root, "gh", "api", f"repos/{repo}/actions/runs/{args.retest}"))
            if (
                not isinstance(run, dict)
                or run.get("head_sha") != revision
                or run.get("head_branch") != branch
                or run.get("event") != "pull_request"
                or run.get("status") != "completed"
                or not isinstance(run.get("head_repository"), dict)
                or run["head_repository"].get("full_name") != repo
                or not any(
                    isinstance(pr, dict)
                    and pr.get("html_url", f"https://github.com/{repo}/pull/{pr.get('number')}")
                    == url
                    for pr in run.get("pull_requests") or []
                )
            ):
                raise ValueError("Retest requires a completed same-repository PR workflow at HEAD")
            capture(root, "gh", "run", "rerun", str(args.retest), "-R", repo)
            print(f"Retest requested for run {args.retest} at {revision}")
            return 0
        checks = capture(
            root,
            "gh",
            "pr",
            "checks",
            url,
            "--json",
            "name,state",
            "--jq",
            ".[] | [.name,.state] | @tsv",
        )
        print(checks or "No checks reported")
        if (
            capture(
                root,
                "gh",
                "pr",
                "view",
                url,
                "--json",
                "headRefOid",
                "--jq",
                ".headRefOid",
            )
            != revision
        ):
            raise ValueError("PR changed while reading checks")
        present = {line.partition("\t")[0] for line in checks.splitlines()}
        missing = sorted(set(args.require_check) - present)
        if missing:
            print("Missing checks: " + ", ".join(missing), file=sys.stderr)
            return 1
        return int(
            not checks or any(not line.endswith("\tSUCCESS") for line in checks.splitlines())
        )
    if not url:
        remote = capture(root, "git", "ls-remote", "--exit-code", "origin", f"refs/heads/{branch}")
        if remote.split()[0] != capture(root, "git", "rev-parse", "HEAD"):
            raise ValueError("Push the current branch to origin before creating a PR")
        command = [
            "gh",
            "pr",
            "create",
            "-R",
            repo,
            "--base",
            base,
            "--head",
            branch,
            "--fill",
        ]
        if args.title:
            command.extend(["--title", args.title])
        if args.body:
            command.extend(["--body", args.body])
        if args.draft:
            command.append("--draft")
        url = capture(root, *command)
    print(url)
    clipboard(url)
    if not args.no_browser:
        opener = shutil.which("termux-open-url") or shutil.which("xdg-open")
        if opener:
            try:
                subprocess.run([opener, url], timeout=10, check=True)
            except (OSError, subprocess.SubprocessError) as exc:
                print(f"Browser warning: {exc}", file=sys.stderr)
    return 0


def main(arguments: list[str] | None = None) -> int:
    """Dispatch developer commands without requiring quality configuration."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="action", required=True)
    pr = commands.add_parser("open-pr", aliases=["pr"])
    modes = pr.add_mutually_exclusive_group()
    modes.add_argument("--status", action="store_true")
    modes.add_argument("--retest", type=int, metavar="RUN_ID")
    pr.add_argument("--require-check", action="append", default=[])
    pr.add_argument("--base")
    pr.add_argument("--title")
    pr.add_argument("--body")
    pr.add_argument("--draft", action="store_true")
    pr.add_argument("--no-browser", action="store_true")
    for name in ("watch-ci", "ci-logs"):
        command = commands.add_parser(name)
        command.add_argument("run_id", type=int)
        command.add_argument("--target-repo")
    args = parser.parse_args(arguments)
    root = args.repo.resolve()
    try:
        if args.action in {"open-pr", "pr"}:
            if args.require_check and not args.status:
                parser.error("--require-check requires --status")
            return open_pr(root, args)
        repo = args.target_repo or repository(root)
        return report_main(
            [
                "--run",
                str(args.run_id),
                "--target-repo",
                repo,
                "--watch",
                "--clipboard",
            ]
        )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
