"""Release-first terminal interface with no repository or workflow administration."""

import argparse
import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from forge_core import theme
from forge_core.redaction import sanitize
from forge_release.console import execute
from forge_release.consumer_view import ConsumerView, graph
from forge_release.contracts import FILENAME
from forge_release.dashboard import git_context, report_lines
from forge_release.discovery import resolve
from forge_release.evidence import latest
from forge_release.operations import ApprovalRequired
from forge_release.provider import GitHub
from forge_release.release_status import label, safe
from forge_release.session import run_session
from forge_release.terminal_state import snapshot


def start_release(args: argparse.Namespace, console: Console) -> None:
    """Use the same persistent interaction as the release command."""
    result = run_session(
        args, execute, lambda message: console.input(Text(message, style=theme.PROMPT))
    )
    if result is not None:
        show_result(console, result)


def start_candidate(args: argparse.Namespace, console: Console) -> None:
    """Select and approve preparation through the shared command handler."""
    choice = console.input("Version [patch/minor/major/custom]: ").strip().lower()
    if not choice:
        return
    if choice not in {"patch", "minor", "major", "custom"}:
        raise ValueError("Unknown version selection")
    explicit = console.input("Version: ").strip() if choice == "custom" else None
    destination = getattr(args, "candidate_branch", None)
    if Path(FILENAME).is_file() and not destination:
        destination = console.input("Candidate branch [automatic]: ").strip() or None
    request = argparse.Namespace(
        **dict(
            vars(args),
            action="prepare-candidate",
            candidate_branch=destination,
            approve=None,
            branch="",
            revision="",
            bump=None if choice == "custom" else choice,
            version=explicit,
        )
    )
    try:
        execute(request)
    except ApprovalRequired as exc:
        console.print(Text(str(exc)))
        if console.input("Prepare candidate [y/N]: ").strip().lower() != "y":
            return
        request.approve = exc.token
        show_result(console, execute(request))
        args.branch = ""
        args.revision = ""
        git_context(args)


def show_result(console: Console, result: dict[str, object]) -> None:
    """Leave a readable final status after a live watch closes."""
    state = str(result.get("state", "unknown"))
    style = (
        theme.SUCCESS
        if state in {"verified", "prepared"}
        else theme.ERROR
        if state == "failed"
        else theme.WARNING
    )
    body = Text(f"Release status: {safe(state)}", style=style)
    session = result.get("session")
    if isinstance(session, dict):
        done = [safe(row["name"]) for row in session["stages"] if row["state"] == "PASS"]
        body.append(f"\nElapsed {session['elapsed']:.1f}s", style=theme.SECONDARY)
        if done:
            body.append("\nDone  " + " · ".join(done), style=theme.SUCCESS)
        if session["recommended_action"] and not result.get("recovery"):
            body.append("\nNext  " + safe(session["recommended_action"]), style=theme.PRIMARY)
    if stage := result.get("stage"):
        body.append(f"\nStage: {safe(label(str(stage)))}", style=theme.BODY)
    if error := result.get("error"):
        body.append(f"\nError: {safe(error)}", style=theme.ERROR)
    for field in (
        "version",
        "revision",
        "integrated",
        "publish",
        "certify",
        "publication",
        "run_id",
        "certification_run",
        "hosted_certification",
        "certification",
        "request",
        "recovery",
        "maintenance_warning",
    ):
        if value := result.get(field):
            body.append(f"\n{field.capitalize()}: {safe(value)}")
    consumers = result.get("consumers")
    if isinstance(session, dict) and session.get("consumers"):
        body.append("\n")
        body.append_text(graph(session["consumers"]))
    elif isinstance(consumers, list):
        for row in consumers:
            item = row["consumer"]
            body.append(
                f"\n{safe(item['repository'])} ({safe(item['policy'])}) {safe(row['state'])}"
            )
    runs = result.get("runs")
    if isinstance(runs, list):
        for run in runs:
            if not isinstance(run, dict) or run.get("conclusion") == "success":
                continue
            body.append(
                f"\nRun #{safe(run.get('id', '?'))}: "
                f"{safe(run.get('conclusion') or run.get('status', 'unknown'))}",
                style=style,
            )
            if url := run.get("html_url"):
                body.append(f"\n{safe(url)}", style=theme.NAVIGATION)
    if state == "failed":
        body.append("\nInspect the failed stage before retrying.", style=theme.SECONDARY)
    console.print(Panel(body, title="Release result", border_style=style))


def simple_dashboard(args: argparse.Namespace) -> int:
    """Show only release, monitoring, history and exit."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Interactive terminal required")
    git_context(args)
    if not args.repository:
        raise ValueError("Open a GitHub repository before launching Forge Release")
    console = Console()
    provider = GitHub(args.repository)
    while True:
        context = resolve(Path.cwd(), args.profile, args.repository)
        context.require_enrollment()
        args.branch, args.revision = context.source, context.revision
        selected, policy = context.profile_name, context.policy
        version = context.version
        try:
            installed = installed_version("forge-ci")
        except PackageNotFoundError:
            installed = "Unavailable"
        published = "Unavailable"
        try:
            releases = provider.releases()
            tags = [
                r["tag_name"] for r in releases if not r.get("draft") and not r.get("prerelease")
            ]
            published = tags[0] if tags else "None"
        except (OSError, ValueError, KeyError):
            releases = []
        status = snapshot(context, provider, releases)
        saved = latest(
            "release-progress", f"{context.repository}@{version}", authenticated_only=True
        )
        rows = ConsumerView(
            context.contract.get("consumer_qualification", {}).get("consumers", [])
        ).report()
        if saved.get("binding") == context.describe():
            progress = saved["progress"]
            status["session"] = f"{progress['state']} · {progress['elapsed']:.1f}s"
            if progress["activity"]:
                status["session"] += " · " + progress["activity"]
            status["next"] = progress["recommended_action"]
            rows = progress.get("consumers") or rows
        content = Text(style=theme.BODY)
        content.append(f"Product: {args.repository}\n", style=f"bold {theme.BODY}")
        content.append(f"Profile: {selected} | Engine: {policy.get('distribution', 'local')}\n")
        content.append(f"{context.contract_source} | {context.contract['target']}\n")
        content.append(
            "Artifacts: "
            + ", ".join(item["file"] for item in context.describe()["artifacts"])
            + "\n"
        )
        for key in (
            "session",
            "next",
            "workflow readiness",
            "checkout qualification",
            "historical qualification",
            "hosted qualification",
            "integration",
            "publication",
            "certification",
            "recovery",
        ):
            if status.get(key):
                content.append(f"{key.capitalize()}: {safe(status[key])}\n")
        if rows:
            content.append_text(graph(rows, limit=2 if console.width < 60 else 4))
            content.append("\n  D  Dependency graph and gate results\n", style=theme.NAVIGATION)
        content.append("Branch: ", style=theme.SECONDARY)
        content.append((args.branch or "Detached checkout") + "\n\n", style=theme.BRANCH)
        content.append("Published: ", style=theme.SECONDARY)
        content.append(
            published, style=theme.PUBLISHED if published.startswith("v") else theme.WARNING
        )
        content.append(f"\nInstalled Forge DevCore: {installed}\n", style=theme.SECONDARY)
        content.append("Candidate product version: ", style=theme.SECONDARY)
        content.append(str(version) + "\n\n", style=theme.PRIMARY)
        for number, menu_label in enumerate(
            (
                status["action"],
                "Monitor existing release",
                "Release history",
                "Prepare candidate",
                "Exit",
            ),
            1,
        ):
            content.append(f"  {number}  ", style=theme.MENU_NUMBER)
            content.append(menu_label + "\n", style=theme.PRIMARY if number == 1 else theme.BODY)
        console.clear()
        console.print(
            Panel(
                content,
                title=Text("Forge Release", style=theme.TITLE),
                border_style=theme.BORDER,
                padding=(0, 0) if console.width < 60 else (1, 2),
            )
        )
        try:
            prompt = "Select [1-5, D]: " if rows else "Select [1-5]: "
            choice = console.input(Text(prompt, style=theme.PROMPT)).strip().lower()
            if choice in {"5", "q", ""}:
                return 0
            if choice == "d" and rows:
                console.print(graph(rows))
            elif choice == "1" and (status["completed"] or status["action"] == "Inspect release"):
                data = {**context.describe(), **status}
                console.print(Text(sanitize("\n".join(report_lines(data)))))
            elif choice == "1":
                if not args.branch:
                    raise ValueError("Switch to a named source branch before releasing")
                start_release(args, console)
            elif choice == "2":
                saved = latest("watch", args.repository)
                if not saved.get("runs"):
                    raise ValueError("No recorded release workflow")
                request = argparse.Namespace(
                    **dict(
                        vars(args),
                        action="resume",
                        run=saved["runs"],
                        revision=saved["revision"],
                    )
                )
                result = execute(request)
                show_result(console, result)
            elif choice == "3":
                for release in releases:
                    console.print(
                        Text(f"{release['tag_name']}  {release.get('published_at') or ''}")
                    )
            elif choice == "4":
                start_candidate(args, console)
            else:
                continue
        except (OSError, ValueError, KeyError) as exc:
            show_result(console, {"state": "failed", "error": sanitize(str(exc))})
        except (EOFError, KeyboardInterrupt):
            return 0
        console.input(Text("Enter to return ", style=theme.PROMPT))
