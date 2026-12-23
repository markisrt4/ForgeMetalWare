"""Interactive release monitoring with bounded, asynchronous read-only views."""

import argparse
import os
import queue
import select
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from rich.panel import Panel
from rich.text import Text

from forge_core.clipboard import copy
from forge_core.ecosystem import Record, profile
from forge_core.live_report import LiveReport
from forge_core.redaction import sanitize
from forge_release.console import execute, options
from forge_release.evidence import latest, require_local
from forge_release.operations import ApprovalRequired, gate
from forge_release.provider import GitHub
from forge_release.selection import dispatch_menu, select_target

VIEWS = ("overview", "status", "ecosystem", "versions", "jobs", "logs")
LABELS = ("Overview", "Runs", "Consumers", "Platform", "Jobs", "Logs")
COMPACT_LABELS = ("Home", "Runs", "Repos", "Tools", "Jobs", "Logs")


def report_lines(data: Record, depth: int = 0) -> list[str]:
    """Render structured records without JSON punctuation or markup."""
    lines: list[str] = []
    for key, value in data.items():
        label = str(key).replace("_", " ")
        if isinstance(value, dict):
            lines.append("  " * depth + label)
            lines.extend(report_lines(value, depth + 1) or ["  " * (depth + 1) + "None"])
        elif isinstance(value, list):
            lines.append("  " * depth + label)
            for item in value:
                if isinstance(item, dict):
                    lines.extend(report_lines(item, depth + 1))
                else:
                    lines.append("  " * (depth + 1) + str(item))
        else:
            lines.append("  " * depth + f"{label}: {value}")
    return lines


def run_lines(rows: list[Record]) -> list[str]:
    """Keep one selectable line per workflow run."""
    return [
        f"{str(row.get('conclusion') or row.get('status') or 'unknown').upper():12} "
        f"{row.get('name', 'Workflow')} #{row.get('id', '?')}"
        for row in rows
    ]


def run_actions(row: Record) -> list[str]:
    """Offer only operations appropriate to the observed workflow state."""
    actions = ["jobs", "logs", "artifacts", "watch"]
    if row.get("status") in {"queued", "in_progress", "waiting", "pending", "requested"}:
        actions.append("cancel")
    if (
        row.get("status") == "completed"
        and row.get("conclusion") == "failure"
        and not str(row.get("path", "")).endswith(("package-release.yml", "resume-release.yml"))
    ):
        actions.append("rerun")
    return actions


def run_command(args: argparse.Namespace, row: Record, action: str) -> list[str]:
    """Bind a contextual command to the selected repository and run."""
    if action not in run_actions(row):
        raise ValueError("Action unavailable for selected run")
    command = [action, "--repository", args.repository, "--run", str(int(row["id"]))]
    if args.profile:
        command.extend(["--profile", args.profile])
    if row.get("head_sha"):
        command.extend(["--revision", row["head_sha"]])
    return command


def action_menu(args: argparse.Namespace, row: Record) -> None:
    """Preview commands and require the existing CLI approval challenge."""
    actions = run_actions(row)
    print(f"Workflow #{row['id']}")
    for index, action in enumerate(actions, 1):
        print(f"{index}. {action}")
    choice = input("Action number (Enter to return): ").strip()
    if not choice.isdecimal() or not 1 <= int(choice) <= len(actions):
        return
    action = actions[int(choice) - 1]
    command = run_command(args, row, action)
    executable = str(Path(sys.executable).with_name("forge-release"))
    print(shlex.join(["forge-release", *command]))
    if action in {"cancel", "rerun"}:
        if input("Request approval challenge? [y/N] ").lower() != "y":
            return
        subprocess.run([executable, *command], check=False)
        token = input("Approval token (Enter to abort): ").strip()
        if not token:
            return
        command.extend(["--approve", token])
    subprocess.run([executable, *command], check=False)
    input("Enter to return ")


@dataclass
class Navigation:
    """Keep selection independent of provider calls."""

    index: int = 0
    offset: int = 0

    def move(self, key: str) -> None:
        """Navigate tabs or select a row."""
        if key in ("h", "l", "\t", "\x1b[C", "\x1b[D"):
            self.index = (self.index + (-1 if key in ("h", "\x1b[D") else 1)) % len(VIEWS)
            self.offset = 0
        elif key in ("j", "k", "\x1b[A", "\x1b[B"):
            self.offset = max(0, self.offset + (1 if key in ("j", "\x1b[B") else -1))


def git_context(args: argparse.Namespace) -> None:
    """Use the current checkout for monitoring unless explicitly overridden."""

    def git(*command: str) -> str:
        return subprocess.check_output(
            ["git", *command], text=True, stderr=subprocess.DEVNULL, timeout=3
        ).strip()

    try:
        remote = git("remote", "get-url", "origin")
        if remote.startswith("git@github.com:"):
            repository = remote.split(":", 1)[1]
        else:
            parsed = urlsplit(remote)
            repository = parsed.path.strip("/") if parsed.hostname == "github.com" else ""
        repository = repository.removesuffix(".git")
        if repository.count("/") != 1:
            return
        if args.repository and args.repository.casefold() != repository.casefold():
            return
        args.repository = args.repository or repository
        branch = git("branch", "--show-current")
        if not args.branch or args.branch == branch:
            args.branch = args.branch or branch
            args.revision = args.revision or git("rev-parse", "HEAD")
    except (OSError, ValueError, subprocess.SubprocessError):
        return


def release_overview(args: argparse.Namespace) -> Record:
    """Display exact evidence, never infer publication readiness."""
    result: Record = {
        "revision": args.revision or "Unknown",
        "local validation": "UNKNOWN",
        "next action": "Inspect checkout and run local release validation",
        "hosted qualification": "UNKNOWN",
        "main integration": "UNKNOWN",
        "official packaging": "NOT VERIFIED",
        "publication": "NOT VERIFIED",
        "consumer certification": "NOT VERIFIED",
    }
    candidate = argparse.Namespace(**vars(args))
    candidate.action = "candidate"
    try:
        local = execute(candidate)
        result["version"] = local.get("version", "Unknown")
        if local.get("revision") == args.revision:
            require_local(args.repository, args.revision)
            result["local validation"] = "VERIFIED"
            result["next action"] = "Inspect required hosted qualification"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    if not args.repository or not args.revision or not args.branch:
        return result
    policy = profile(args.profile)
    rules = policy.get("policy", {})
    workflows = rules.get("qualification", [])
    if args.repository.casefold() != str(policy.get("distribution", "")).casefold():
        result["hosted qualification"] = "Repository differs from profile distribution"
        result["next action"] = "Verify repository identity and profile configuration"
        return result
    provider = GitHub(args.repository)
    states: Record = {}
    for workflow in workflows:
        states[workflow] = "UNKNOWN"
        try:
            rows = provider.runs(args.branch, args.revision, workflow)
            if rows:
                row = rows[0]
                if row.get("status") != "completed":
                    states[workflow] = str(row.get("status", "unknown")).upper()
                elif row.get("conclusion") != "success":
                    states[workflow] = str(row.get("conclusion", "unknown")).upper()
                else:
                    gate(provider, row["id"], args.repository, args.revision, args.branch, workflow)
                    states[workflow] = "VERIFIED"
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
    result["hosted qualification"] = states or "NO POLICY"
    target = rules.get("branch")
    if target:
        try:
            result["main integration"] = (
                "VERIFIED" if provider.revision(target) == args.revision else "NOT INTEGRATED"
            )
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
    publication = latest("publication", args.repository)
    if publication.get("revision") == args.revision and publication.get("run_id"):
        try:
            number = int(publication["run_id"])
            run = provider.run(number)
            if (
                run.get("head_sha") != args.revision
                or run.get("repository", {}).get("full_name") != args.repository
                or run.get("path") != ".github/workflows/package-release.yml"
            ):
                raise ValueError("Publication run identity mismatch")
            result["release run"] = number
            result["release status"] = run.get("conclusion") or run.get("status")
            for job in provider.jobs(number):
                name = job["name"]
                state = job.get("conclusion") or job.get("status") or "unknown"
                if name.startswith("package"):
                    result["official packaging"] = state
                elif name == "publish":
                    result["publication"] = state
                elif name == "certify":
                    result["consumer certification"] = state
                if job.get("status") == "in_progress":
                    result["active job"] = name
                    for step in job.get("steps", []):
                        if step.get("status") == "in_progress":
                            result["active step"] = step["name"]
            result["next action"] = (
                "Release complete"
                if result["consumer certification"] == "success"
                else "Inspect release run" if run.get("status") == "completed"
                else "Waiting for GitHub"
            )
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            result["release observation error"] = sanitize(str(exc))
    return result


def read_view(args: argparse.Namespace, name: str) -> Record:
    """Fetch only the selected read-only view."""
    if name == "overview":
        return release_overview(args)
    args.action = name
    return execute(args)


class ReleaseView(LiveReport):
    """Render structured views while provider requests run off the input loop."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.navigation = Navigation()
        self.lines = ["Loading release overview..."]
        self.rows: list[Record] = []
        self.selected_run: int | None = args.run[0] if args.run else None
        self.results: queue.Queue[tuple[int, Record]] = queue.Queue()
        self.pending = False
        self.generation = 0
        self.loading = False
        self.started_at = time.monotonic()
        self.last_refresh = 0.0
        self.refresh_error = False
        super().__init__(title="Forge Release", show_pytest=False)

    def dashboard(self) -> Panel:
        width, height = shutil.get_terminal_size()
        nav = self.navigation
        content = Text(no_wrap=True, overflow="ellipsis")
        content.append(f"{self.args.repository or 'Local repository'}\n", style="bold cyan")
        content.append(f"{self.args.branch or 'All branches'}\n", style="dim")
        content.append(f"Profile: {self.args.profile or os.getenv('FORGE_PROFILE', 'standalone')}\n")
        for index, label in enumerate(COMPACT_LABELS if width < 75 else LABELS):
            content.append(label + " ", style="reverse cyan" if index == nav.index else "dim")
        content.append("\n\n")
        run_view = VIEWS[nav.index] in {"status", "jobs", "logs"}
        count = max(1, height - (13 if run_view else 12))
        selected = min(nav.offset, max(0, len(self.lines) - 1))
        start = max(0, selected - count + 1)
        for index, line in enumerate(self.lines[start : start + count], start):
            style = (
                "green"
                if line.startswith("SUCCESS")
                else (
                    "red"
                    if line.startswith("FAILURE")
                    else "cyan"
                    if line.startswith(("IN_PROGRESS", "QUEUED"))
                    else ""
                )
            )
            if line.endswith(": FAILURE"):
                style = "red"
            elif line.endswith(": VERIFIED"):
                style = "green"
            elif line.endswith((": UNKNOWN", ": NOT VERIFIED", ": NO POLICY")):
                style = "dim"
            elif line.endswith((": NOT INTEGRATED", ": REQUIRED")):
                style = "yellow"
            if line.startswith("revision: ") and len(line) == 50:
                line = line[:18]
            content.append(
                ("> " if index == selected else "  ") + line + "\n",
                style=("bold " + style).strip() if index == selected else style,
            )
        if self.last_refresh:
            age = int(time.monotonic() - self.last_refresh)
            status = "Last successful refresh" if not self.refresh_error else "Stale data"
            content.append(f"\n{status}: {age}s ago\n", style="dim")
        content.append("\n←/→ Tabs  ↑/↓ Select\n", style="cyan")
        if run_view:
            actions = "  a Actions" if VIEWS[nav.index] == "status" else ""
            content.append(f"Enter Jobs  L Logs{actions}\n", style="cyan")
        content.append("R Release  w Resume monitoring\n", style="bold cyan")
        content.append("r Refresh  c Copy  q Quit", style="cyan")
        return Panel(
            content,
            title="Forge Release",
            border_style="cyan",
            subtitle="Refreshing..." if self.loading else LABELS[nav.index],
        )

    def load(self) -> None:
        """Schedule one request at a time; discard results for obsolete tabs."""
        self.generation += 1
        self.pending = True
        self.start_request()

    def start_request(self) -> None:
        """Start a bounded background read."""
        if self.loading or not self.pending:
            return
        self.pending = False
        self.loading = True
        generation = self.generation
        name = VIEWS[self.navigation.index]
        args = argparse.Namespace(**vars(self.args))
        if name in {"jobs", "logs"}:
            args.run = [self.selected_run] if self.selected_run is not None else []

        def worker() -> None:
            try:
                data = read_view(args, name)
            except Exception as exc:  # noqa: BLE001 - isolate background worker failures
                data = {"error": sanitize(str(exc))}
            self.results.put((generation, data))

        threading.Thread(target=worker, daemon=True).start()

    def collect(self) -> None:
        """Apply completed reads on the input thread."""
        try:
            generation, data = self.results.get_nowait()
        except queue.Empty:
            return
        self.loading = False
        if generation == self.generation:
            self.refresh_error = "error" in data or "release observation error" in data
            if not self.refresh_error:
                self.last_refresh = time.monotonic()
            self.rows = data.get("runs", [])
            if "runs" in data:
                lines = run_lines(self.rows)
            elif "logs" in data:
                lines = str(data["logs"]).splitlines()
            else:
                lines = report_lines(data)
            self.lines = [sanitize(line) for line in lines] or ["No matching records"]
            self.navigation.offset = min(self.navigation.offset, len(self.lines) - 1)
        self.start_request()
        self.refresh()

    def open_run(self, target: str) -> None:
        """Drill into the selected run without changing hosted state."""
        if VIEWS[self.navigation.index] == "status":
            if self.loading or not self.rows:
                return
            row = self.rows[min(self.navigation.offset, len(self.rows) - 1)]
            self.selected_run = int(row["id"])
        if self.selected_run is not None:
            self.navigation.index = VIEWS.index(target)
            self.navigation.offset = 0
            self.lines = ["Loading selected run..."]
            self.load()


def release_menu(args: argparse.Namespace) -> None:
    """Confirm the exact release once, then execute the guarded lifecycle."""
    request = argparse.Namespace(**dict(vars(args), action="release", approve=None))
    try:
        execute(request)
    except ApprovalRequired as exc:
        if not exc.token:
            raise
        print(sanitize(str(exc).split(" and supply --approve ", 1)[0]))
        if input("Release this revision? [y/N] ").strip().lower() != "y":
            return
        request.approve = exc.token
        print("\n".join(report_lines(execute(request))))


def dashboard(args: argparse.Namespace) -> int:
    """Monitor read-only views; delegate explicit commands to existing guards."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Use status --json outside an interactive terminal")
    git_context(args)
    args.repository = args.repository or profile(args.profile).get("distribution", "")
    view = ReleaseView(args)
    try:
        if view.input_fd is None or view.live is None:
            raise ValueError("Interactive terminal unavailable")
        view.load()
        refresh = time.monotonic() + 15
        while view.input_fd is not None:
            view.collect()
            if time.monotonic() >= refresh:
                if (
                    VIEWS[view.navigation.index] in {"overview", "status", "jobs"}
                    and not view.loading
                ):
                    view.load()
                refresh = time.monotonic() + 15
            if not select.select([view.input_fd], [], [], 0.25)[0]:
                continue
            key = os.read(view.input_fd, 12).decode(errors="ignore")
            if key.lower() in {"q", "\x04"}:
                break
            if key.lower() == "c":
                copy("\n".join(view.lines).encode())
            elif key in {"\r", "\n", "L"}:
                view.open_run("logs" if key == "L" else "jobs")
            elif key.lower() == "a" and VIEWS[view.navigation.index] == "status":
                if view.rows and not view.loading:
                    row = view.rows[min(view.navigation.offset, len(view.rows) - 1)]
                    view.close()
                    try:
                        action_menu(args, row)
                    except (EOFError, KeyboardInterrupt, OSError, ValueError):
                        pass
                    view = ReleaseView(args)
                    view.navigation.index = VIEWS.index("status")
                    view.load()
            elif key in {"R", "w"}:
                view.close()
                try:
                    if key == "R":
                        release_menu(args)
                    else:
                        request = argparse.Namespace(**dict(vars(args), action="resume"))
                        print("\n".join(report_lines(execute(request))))
                except (EOFError, KeyboardInterrupt):
                    pass
                except (OSError, ValueError, KeyError, TypeError, sqlite3.Error,
                        subprocess.SubprocessError) as exc:
                    print(sanitize(str(exc)))
                input("Enter to return ")
                view = ReleaseView(args)
                view.load()
            elif key in {"p", "b", "d"}:
                view.close()
                try:
                    if key == "d":
                        dispatch_menu(args)
                    else:
                        select_target(args, key)
                except (EOFError, KeyboardInterrupt):
                    pass
                except (
                    OSError,
                    ValueError,
                    KeyError,
                    TypeError,
                    sqlite3.Error,
                    subprocess.SubprocessError,
                ) as exc:
                    print(sanitize(str(exc)))
                    input("Enter to return ")
                view = ReleaseView(args)
                if key == "d":
                    view.navigation.index = VIEWS.index("status")
                view.load()
            elif key == ":":
                view.close()
                try:
                    command = shlex.split(input("forge-release "))
                    if command and command[0] == "filter":
                        args = options(["dashboard", *command[1:]])
                    elif command and command[0] != "dashboard":
                        executable = Path(sys.executable).with_name("forge-release")
                        subprocess.run([str(executable), *command], check=False)
                        input("Enter to return ")
                except (EOFError, ValueError):
                    pass
                view = ReleaseView(args)
                view.load()
            else:
                previous = view.navigation.index
                view.navigation.move(key)
                view.navigation.offset = min(view.navigation.offset, len(view.lines) - 1)
                if previous != view.navigation.index:
                    view.lines = ["Loading view..."]
                    view.rows = []
                    view.load()
                elif key.lower() == "r":
                    view.load()
                view.refresh()
        return 0
    finally:
        view.close()
