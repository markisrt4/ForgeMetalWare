"""Release-first terminal interface with no repository or workflow administration."""

import argparse
import sys
import tomllib
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from forge_core.redaction import sanitize
from forge_release.console import execute
from forge_release.dashboard import git_context
from forge_release.evidence import latest
from forge_release.operations import ApprovalRequired
from forge_release.provider import GitHub


def start_release(args: argparse.Namespace, console: Console) -> None:
    """Present one approval and delegate all execution to the release engine."""
    request = argparse.Namespace(**dict(vars(args), action="release", approve=None))
    try:
        execute(request)
    except ApprovalRequired as exc:
        if not exc.token:
            raise
        console.print(Text(f"Release {args.repository} at {args.revision[:12]}?"))
        if input("Confirm release [y/N]: ").strip().lower() != "y":
            return
        request.approve = exc.token
        result = execute(request)
        console.print(Text(f"Release status: {result.get('state', 'unknown')}"))
        if result.get("stage"):
            console.print(Text(f"Stage: {result['stage']}"))


def simple_dashboard(args: argparse.Namespace) -> int:
    """Show only release, monitoring, history and exit."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Interactive terminal required")
    git_context(args)
    if not args.repository:
        raise ValueError("Open a GitHub repository before launching Forge Release")
    console = Console()
    provider = GitHub(args.repository)
    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    while True:
        published = "Unavailable"
        try:
            releases = provider.releases()
            tags = [
                r["tag_name"] for r in releases if not r.get("draft") and not r.get("prerelease")
            ]
            published = tags[0] if tags else "None"
        except (OSError, ValueError, KeyError):
            releases = []
        content = Text()
        content.append(args.repository + "\n", style="bold")
        content.append("Branch: ", style="dim")
        content.append((args.branch or "Detached checkout") + "\n\n", style="yellow")
        content.append("Published: ", style="dim")
        content.append(published, style="green" if published.startswith("v") else "yellow")
        content.append("    Next release: ", style="dim")
        content.append(str(version) + "\n\n", style="bold cyan")
        for number, label in enumerate(
            (f"Release {version}", "Monitor existing release", "Release history", "Exit"), 1
        ):
            content.append(f"  {number}  ", style="bold cyan")
            content.append(label + "\n", style="bold green" if number == 1 else "")
        console.clear()
        console.print(
            Panel(
                content,
                title=Text("Forge Release", style="bold cyan"),
                border_style="cyan",
                padding=(1, 2),
            )
        )
        try:
            choice = console.input("[bold cyan]Select [1-4]: [/]").strip().lower()
            if choice in {"4", "q", ""}:
                return 0
            if choice == "1":
                if not args.branch:
                    raise ValueError("Switch to a named source branch before releasing")
                start_release(args, console)
            elif choice == "2":
                saved = latest("publication", args.repository)
                if not saved.get("run_id"):
                    raise ValueError("No recorded publication run")
                request = argparse.Namespace(
                    **dict(
                        vars(args),
                        action="watch",
                        run=[saved["run_id"]],
                        revision=saved["revision"],
                    )
                )
                result = execute(request)
                console.print(Text(f"Release status: {result.get('state', 'unknown')}"))
            elif choice == "3":
                for release in releases:
                    console.print(
                        Text(f"{release['tag_name']}  {release.get('published_at') or ''}")
                    )
            else:
                continue
        except (OSError, ValueError, KeyError) as exc:
            console.print(Text(sanitize(str(exc)), style="red"))
        except (EOFError, KeyboardInterrupt):
            return 0
        input("Enter to return ")
