"""Keyboard-driven release views sharing Forge terminal recovery and CLI guards."""

import argparse
import json
import os
import select
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from rich.panel import Panel
from rich.text import Text

from forge_core.redaction import sanitize
from forge_core.clipboard import copy
from forge_core.live_report import LiveReport
from forge_release.console import execute, options

VIEWS = ("session", "candidate", "versions", "ecosystem", "releases", "workflows", "status",
         "jobs", "logs", "artifacts", "qualification", "certification")


@dataclass
class Navigation:
    """Keep navigation independent of terminal size and provider calls."""

    index: int = 0
    offset: int = 0

    def move(self, key: str) -> None:
        """Move between views or scroll a long report."""
        if key in ("h", "l", "\t", "\x1b[C", "\x1b[D"):
            self.index = (self.index + (-1 if key in ("h", "\x1b[D") else 1)) % len(VIEWS)
            self.offset = 0
        elif key in ("j", "k", "\x1b[A", "\x1b[B"):
            self.offset = max(0, self.offset + (1 if key in ("j", "\x1b[B") else -1))


class ReleaseView(LiveReport):
    """Reuse LiveReport input mode, screen recovery and adaptive rendering."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.navigation = Navigation()
        self.body = "Press r to load the selected view."
        self.started_at = time.monotonic()
        super().__init__(title="Forge Release", show_pytest=False)

    def dashboard(self) -> Panel:
        width, height = shutil.get_terminal_size()
        view = VIEWS[self.navigation.index]
        label = f"{view} · {int(time.monotonic() - self.started_at)}s"
        if width > 65:
            label = f"Forge Release · {self.args.repository or 'local'} · {label}"
        lines = self.body.splitlines()
        count = max(1, height - 6)
        start = min(max(0, len(lines) - count), self.navigation.offset)
        content = Text("\n".join(lines[start:start + count]), no_wrap=True, overflow="ellipsis")
        content.append("\n\nh/l view  j/k scroll  r reload  : command  c copy  q quit", style="cyan")
        return Panel(content, title=Text(label), subtitle=f"{start + 1}/{max(1, len(lines))}")

    def load(self) -> None:
        args = argparse.Namespace(**vars(self.args))
        args.action = VIEWS[self.navigation.index]
        if args.action == "certification":
            args.action = "ecosystem"
        try:
            data = execute(args)
            if VIEWS[self.navigation.index] == "certification":
                data = {name: row["certification"] for name, row in data["repositories"].items()}
            self.body = sanitize(data.get("logs") or json.dumps(data, indent=2))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            self.body = sanitize(str(exc))
        self.refresh()


def dashboard(args: argparse.Namespace) -> int:
    """Never perform a write from a navigation keystroke."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Use status --json outside an interactive terminal")
    view = ReleaseView(args)
    try:
        if view.input_fd is None or view.live is None:
            raise ValueError("Interactive terminal unavailable")
        view.load()
        refresh = time.monotonic() + 15
        while view.input_fd is not None:
            if not select.select([view.input_fd], [], [], 1)[0]:
                if VIEWS[view.navigation.index] in {"status", "jobs"} and time.monotonic() >= refresh:
                    view.load()
                    refresh = time.monotonic() + 15
                continue
            key = os.read(view.input_fd, 12).decode(errors="ignore")
            if key in {"q", "\x04"}:
                break
            if key == "c":
                copy(view.body.encode())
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
                if previous != view.navigation.index or key in {"r", "\r", "\n"}:
                    view.load()
                view.refresh()
        return 0
    finally:
        view.close()
