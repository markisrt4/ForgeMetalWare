"""Line-oriented release selectors used while the live terminal is suspended."""

import argparse
import re
from pathlib import Path

from forge_core.ecosystem import Record, profile
from forge_core.redaction import sanitize
from forge_release.console import execute
from forge_release.ecosystem import inventory
from forge_release.operations import ApprovalRequired
from forge_release.provider import GitHub


def choose(title: str, labels: list[str]) -> int | None:
    """Return a zero-based selection, allowing cancellation."""
    if not labels:
        raise ValueError(f"No available {title}")
    for number, label in enumerate(labels, 1):
        print(f"{number}. {sanitize(label)}")
    answer = input(f"{title} (Enter to return): ").strip()
    if answer.isdecimal() and 1 <= int(answer) <= len(labels):
        return int(answer) - 1
    return None


def select_target(args: argparse.Namespace, key: str) -> None:
    """Replace dependent filters only after a successful selection."""
    repository = args.repository
    branch = revision = ""
    if key == "p":
        policy = profile(args.profile)
        repos = [policy["distribution"]] if policy.get("distribution") else []
        if policy.get("owner"):
            repos.extend(
                f"{policy['owner']}/{name}"
                for name in sorted(inventory(policy, Path.cwd(), args.hosted))
            )
        repos = list(dict.fromkeys(repos))
        index = choose("repositories", repos)
        if index is None:
            return
        repository = repos[index]
    else:
        provider = GitHub(repository)
        heads = provider.branches()
        branches = [row["name"] for row in heads]
        index = choose("branches", branches)
        if index is None:
            return
        branch = branches[index]
        revision = provider.revision(branch)
        if revision != heads[index]["commit"]["sha"]:
            raise ValueError("Remote branch moved or is ambiguous. Select it again.")
        if not re.fullmatch("[0-9a-f]{40}", revision):
            raise ValueError("Invalid remote commit SHA")
    args.repository, args.branch, args.revision = repository, branch, revision
    args.workflow, args.run, args.input = "", [], []
    args.approve = args.gate = None


def prompt_inputs(workflow: str, rules: Record) -> list[str]:
    """Leave defaults, conversion and validation to the dispatch handler."""
    pairs = []
    for name, rule in rules.items():
        if name in {"request_id", "expected_sha"} or (
            workflow == "package-release.yml" and name == "publish"
        ):
            continue
        print(sanitize(f"{name} ({rule.get('type', 'string')})"))
        for field in ("description", "required", "options", "default"):
            if field in rule:
                print(sanitize(f"  {field}: {rule[field]}"))
        value = input("Value (Enter to omit): ")
        if value:
            pairs.append(f"{name}={value}")
    return pairs


def dispatch_menu(args: argparse.Namespace) -> None:
    """Discover at the pinned revision and watch only a confirmed receipt."""
    if not args.branch or not args.revision:
        raise ValueError("Select a remote branch first")
    request = argparse.Namespace(**vars(args))
    request.action, request.workflow, request.approve = "workflows", "", None
    request.run, request.input = [], []
    print(sanitize(f"{args.repository}\n{args.branch}\n{args.revision}"))
    rows = [
        row
        for row in execute(request)["workflows"]
        if row["state"] == "active"
        and row.get("dispatchable")
        and Path(row["path"]).name != "resume-release.yml"
    ]
    index = choose("workflows", [f"{r['name']} ({Path(r['path']).name})" for r in rows])
    if index is None:
        return
    row = rows[index]
    request.workflow = Path(row["path"]).name
    request.input = prompt_inputs(request.workflow, row["inputs"])
    request.action = "dispatch"
    try:
        result = execute(request)
    except ApprovalRequired as exc:
        print(sanitize(str(exc)))
        request.approve = input("Approval token (Enter to abort): ").strip()
        if not request.approve:
            return
        result = execute(request)
    print(sanitize(str(result)))
    args.run, args.workflow = [], ""
    if result["state"] == "confirmed" and result.get("run_id"):
        args.run = [result["run_id"]]
        if input("Watch run? [y/N] ").lower() == "y":
            request.action, request.run = "watch", args.run
            print(sanitize(str(execute(request))))
    input("Enter to return ")
