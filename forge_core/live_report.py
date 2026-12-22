"""Render live execution activity without owning subprocess logs."""

from __future__ import annotations

import codecs
import importlib
import os
import re
import select
import sys
import time
from collections import Counter, deque
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class StageEvent:
    """Describe a stage transition."""

    name: str
    outcome: str
    elapsed: float = 0.0


STAGE_LABELS = {
    "Dependency revisions": "Dependency verification",
    "Tool preflight": "Tool readiness",
    "Environment preflight": "Environment readiness",
    "Environment fingerprint": "Environment consistency",
    "Ruff advisory lint": "Code quality",
    "Ruff mandatory lint": "Code correctness",
    "Ruff formatting": "Code formatting",
    "mypy": "Type safety",
    "pytest": "Automated tests",
    "Package build": "Package validation",
    "Git whitespace": "Whitespace validation",
    "Mypy strict": "Type safety",
    "Pytest": "Automated tests",
    "Python package build": "Package validation",
    "C++ naming": "Naming conventions",
    "Native formatting": "Code formatting",
    "Native matrix": "Native build and tests",
    "Native documentation": "Documentation validation",
    "Native format corrections": "Formatting corrections",
}


def display_stage(name: str, advanced: bool) -> str:
    """Keep technical stage identities separate from presentation labels."""
    return name if advanced else STAGE_LABELS.get(name, name)


@dataclass
class ProvisionActivity:
    """Track only activity reported by the current installer or verifier."""

    operation: str = "Preparing"
    dependency: str = ""
    started: float = 0.0
    finished: float | None = None
    stage_name: str = ""
    hits: int = 0
    misses: int = 0
    failure: str = ""

    def begin(self, stage: str, now: float) -> None:
        """Reset stage context while keeping observed cache totals."""
        self.operation = {
            "pip": "Resolving",
            "Dependency revisions": "Resolving",
            "Native packages": "Installing",
        }.get(stage, "Verifying")
        self.dependency = ""
        self.failure = ""
        self.stage_name = stage
        self.started = now
        self.finished = None

    def update(self, operation: str, dependency: str) -> None:
        """Keep the clock running across repeated installer messages."""
        if (operation, dependency) != (self.operation, self.dependency):
            self.operation, self.dependency = operation, dependency
            self.started = time.monotonic()

    def observe(self, line: str) -> None:
        """Interpret completed lines once, including carriage-return updates."""
        line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        if not line or line.startswith("+ "):
            return
        if re.search(r"\b(?:fatal error:|error:|failed building wheel|\w+Error:)", line, re.I):
            if not self.failure or "fatal error:" in line.lower():
                self.failure = line
            return
        if re.match(r"Using cached\s+\S|Cache hit(?:$|:| for )", line, re.I):
            self.hits += 1
        elif re.match(r"Cache miss(?:$|:| for )", line, re.I):
            self.misses += 1

        if line.startswith("Installing collected packages:"):
            packages = line.partition(":")[2].strip()
            if packages:
                self.update("Installing", packages)
            return

        for operation, pattern in (
            ("Resolving", r"Collecting|Resolving|Processing|Obtaining|Using cached"),
            ("Downloading", r"Downloading|Fetching"),
            ("Compiling", r"Building (?:wheel|editable) for|Compiling|Building"),
            ("Installing", r"Installing"),
            ("Verifying", r"Verifying|Checking|Requirement already satisfied:"),
        ):
            match = re.match(rf"(?:{pattern})\s+([^\s,]+)", line, re.I)
            if match:
                dependency = match[1].split("?")[0].rsplit("/", 1)[-1]
                self.update(operation, dependency)
                break


class LiveReport:
    """Display bounded recent activity in an interactive terminal."""

    def __init__(
        self,
        *,
        plain: bool = False,
        stages: list[str] | None = None,
        title: str = "Validation",
        show_pytest: bool = True,
        provisioning: bool = False,
    ) -> None:
        self.live: Any = None
        self.input_fd: int | None = None
        self.input_settings: Any = None
        self.events = [StageEvent(name, "WAIT") for name in stages or []]
        self.title = title
        self.show_pytest = show_pytest
        self.provision = ProvisionActivity() if provisioning else None
        self.advanced = os.environ.get("FORGE_CI_DISPLAY", "standard") == "advanced"
        self.stage_started = self.started = time.monotonic()
        self.activity: deque[str] = deque(maxlen=6)
        self.pending_cr = False
        self.last_redraw = ""
        self.partial = ""
        self.cancelling = False
        self.pytest_percent: int | None = None
        self.pytest_active = False
        self.pytest_failed = False
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        if plain:
            return
        if any(
            os.environ.get(key, "").lower() in {"1", "true"} for key in ("CI", "GITHUB_ACTIONS")
        ):
            return
        if provisioning and (
            not sys.stdout.isatty() or not sys.stderr.isatty() or os.getenv("TERM") == "dumb"
        ):
            return
        if not sys.stdout.isatty() or os.environ.get("TERM") == "dumb":
            print("Forge CI TUI unavailable: noninteractive terminal.", file=sys.stderr)
            return
        try:
            module = importlib.import_module("rich.live")
            self.live = module.Live(
                get_renderable=self.dashboard,
                refresh_per_second=4,
                transient=True,
                # Reflow on rotation can strand old frames in Termux scrollback.
                screen=bool(os.getenv("TERMUX_VERSION")) or sys.platform == "android",
            )
            self.live.start()
            if not provisioning:
                self.enable_keys()
        except KeyboardInterrupt:
            self.close()
            raise
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            self.close()
            print(
                f"Forge CI TUI unavailable: {exc}. Run forge-ci doctor.",
                file=sys.stderr,
            )

    def enable_keys(self) -> None:
        """Enable nonblocking display controls on an interactive POSIX terminal."""
        if os.name != "posix" or not sys.stdin.isatty():
            return
        try:
            termios = importlib.import_module("termios")
            fd = sys.stdin.fileno()
            settings = termios.tcgetattr(fd)
            updated = termios.tcgetattr(fd)
            updated[3] &= ~(termios.ICANON | termios.ECHO)
            updated[6][termios.VMIN] = 0
            updated[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, updated)
            self.input_fd, self.input_settings = fd, settings
        except (ImportError, OSError, ValueError):
            return

    def poll_keys(self) -> None:
        """Toggle presentation without changing validation or signal handling."""
        if self.input_fd is None:
            return
        try:
            if select.select([self.input_fd], [], [], 0)[0]:
                keys = os.read(self.input_fd, 64)
                if sum(key in b"aA" for key in keys) % 2:
                    self.advanced = not self.advanced
        except OSError:
            self.restore_keys()

    def restore_keys(self) -> None:
        """Restore the original terminal settings on every exit path."""
        fd, self.input_fd = self.input_fd, None
        if fd is not None:
            try:
                termios = importlib.import_module("termios")
                termios.tcsetattr(fd, termios.TCSANOW, self.input_settings)
            except (ImportError, OSError, ValueError):
                pass

    def dashboard(self) -> Any:
        """Build a responsive dashboard from current execution state."""
        self.poll_keys()
        rich_text = importlib.import_module("rich.text").Text
        table = importlib.import_module("rich.table").Table
        panel = importlib.import_module("rich.panel").Panel
        group = importlib.import_module("rich.console").Group
        bar = importlib.import_module("rich.progress_bar").ProgressBar
        events = list(self.events)
        counts = Counter(event.outcome for event in events)
        completed = sum(
            counts[key]
            for key in ("PASS", "CACHED PASS", "FAIL", "WARN", "SKIP", "NOT EVALUATED", "CANCELLED")
        )
        total = len(events)
        percent = int(100 * completed / total) if total else 0
        progress_style = (
            "yellow"
            if self.cancelling or counts["CANCELLED"]
            else "red"
            if counts["FAIL"]
            else "green"
            if total and completed == total
            else "cyan"
        )
        width, height = self.live.console.size if self.live is not None else (100, 40)
        narrow = width < 64 or height < 15
        now = time.monotonic()
        duration = now - self.started
        if self.provision is not None:
            task = self.provision
            end = task.finished if task.finished is not None else now
            stage_name = task.stage_name or self.title
            elapsed = max(0.0, end - task.started) if task.stage_name else 0.0
            stage_elapsed = max(0.0, end - self.stage_started)
            status = f"{task.operation} {task.dependency or stage_name}"
            rows = [
                rich_text("Cancelling..." if self.cancelling else status, style=progress_style),
                rich_text(f"Stage {stage_elapsed:.1f}s | {stage_name}"),
                rich_text(f"Operation {elapsed:.1f}s | Total {duration:.1f}s"),
            ]
            if task.hits or task.misses:
                rows.append(rich_text(f"Cache hits {task.hits} | misses {task.misses}"))
            if task.failure:
                rows.append(rich_text(task.failure, style="bold red"))
            available = min(6, height - len(rows) - 4)
            if available > 0:
                recent = self.recent_lines()[-available:]
                rows.extend(rich_text(line, style="dim") for line in recent)
            for row in rows:
                row.no_wrap = True
                row.overflow = "ellipsis"
            if height < 6 or width < 24:
                return rows[0]
            return panel(group(*rows), title="Provisioning", border_style=progress_style)
        heading = rich_text(
            f"{completed}/{total}  {percent}%  {duration:.1f}s"
            if narrow
            else f"{self.title} | {duration:.1f}s | {completed}/{total} stages ({percent}%)",
            style="bold cyan",
            no_wrap=True,
            overflow="ellipsis",
        )
        grid = table(expand=True, box=None, pad_edge=False)
        grid.add_column("Status", no_wrap=True)
        grid.add_column("Stage", overflow="ellipsis", no_wrap=True)
        grid.add_column("Time", justify="right", no_wrap=True)
        styles = {
            "PASS": "green",
            "CACHED PASS": "green",
            "FAIL": "bold red",
            "CANCELLED": "bold yellow",
            "WARN": "yellow",
            "RUN": "bold cyan",
            "WAIT": "dim",
            "SKIP": "dim",
            "NOT EVALUATED": "dim",
        }
        activity_height = min(8, max(3, height - len(events) - 10))
        visible_count = max(1, height - activity_height - 10)
        active_index = next(
            (index for index, event in enumerate(events) if event.outcome == "RUN"),
            max(0, completed - 1),
        )
        start = min(
            max(0, active_index - visible_count + 1),
            max(0, total - visible_count),
        )
        for event in events[start : start + visible_count]:
            elapsed = event.elapsed
            if event.outcome == "RUN":
                elapsed = time.monotonic() - self.stage_started
            grid.add_row(
                rich_text(event.outcome, style=styles.get(event.outcome, "")),
                rich_text(display_stage(event.name, self.advanced)),
                "-" if event.outcome == "WAIT" else f"{elapsed:.2f}s",
            )
        stats = rich_text(no_wrap=True, overflow="ellipsis")
        compact = width < 90 or narrow
        for key in (
            "PASS",
            "CACHED PASS",
            "FAIL",
            "WARN",
            "SKIP",
            "NOT EVALUATED",
            "CANCELLED",
            "WAIT",
        ):
            if compact and (not counts[key] or key == "WAIT"):
                continue
            label = "CACHED" if compact and key == "CACHED PASS" else key
            stats.append(f"{counts[key]} {label}  ", style=styles[key])
        if narrow:
            active = events[active_index] if events else None
            status = display_stage(active.name, self.advanced) if active else self.title
            if self.pytest_active and self.pytest_percent is not None:
                status = f"{self.pytest_percent}% {status}"
            if active and active.outcome != "RUN":
                status = f"{active.outcome} {status}"
            if self.cancelling:
                status = "Cancelling..."
            current = rich_text(
                status,
                style="bold yellow" if self.cancelling else progress_style,
                no_wrap=True,
                overflow="ellipsis",
            )
            if height < 6 or width < 24:
                return current
            rows = [heading, current, stats]
            if height >= 8:
                rows.insert(
                    2,
                    rich_text(
                        self.partial or (self.activity[-1] if self.activity else ""),
                        style=self.activity_style(),
                        no_wrap=True,
                        overflow="ellipsis",
                    ),
                )
            return panel(
                group(*rows),
                title="ForgeMetalWare",
                border_style="cyan",
                height=len(rows) + 2,
            )
        activity = rich_text(
            "\n".join(self.recent_lines()[-(activity_height - 2) :]) or "Waiting for output...",
            no_wrap=True,
            overflow="ellipsis",
            style=self.activity_style(),
        )
        pytest_progress = [
            rich_text("Waiting for test progress", style="dim"),
            bar(total=100, completed=0, complete_style=progress_style),
        ]
        if self.pytest_active and self.pytest_percent is not None:
            pytest_progress = [
                rich_text(
                    f"pytest {self.pytest_percent}%"
                    if narrow
                    else f"{display_stage('pytest', self.advanced)} progress: {self.pytest_percent}%",
                    style="bold cyan",
                ),
                bar(
                    total=100,
                    completed=self.pytest_percent,
                    complete_style=progress_style,
                    finished_style=progress_style,
                ),
            ]
        return panel(
            group(
                heading,
                bar(
                    total=max(total, 1),
                    completed=completed,
                    complete_style=progress_style,
                    finished_style=progress_style,
                ),
                grid,
                *(pytest_progress if self.show_pytest else []),
                panel(activity, title="Recent activity", height=activity_height),
                stats,
                rich_text(
                    "Cancelling... Ctrl+C to force termination"
                    if self.cancelling
                    else (
                        f"{'Advanced' if self.advanced else 'Standard'} | "
                        + ("A: toggle | " if self.input_fd is not None else "")
                        + "Ctrl+C to cancel"
                    ),
                    no_wrap=True,
                    overflow="ellipsis",
                    style="bold yellow" if self.cancelling else "dim",
                ),
            ),
            title="ForgeMetalWare",
            border_style="cyan",
            height=activity_height
            + len(events[start : start + visible_count])
            + (9 if self.show_pytest else 7),
        )

    def refresh(self) -> None:
        """Refresh the display without interpreting subprocess markup."""
        if self.live is not None:
            try:
                self.live.refresh()
            except (OSError, RuntimeError, ValueError):
                self.close()

    def stage(self, event: StageEvent) -> None:
        """Record a stage transition and preserve planned stage order."""
        if self.provision is not None:
            self.partial += self.decoder.decode(b"", final=True)
            self.decoder.reset()
            if self.partial:
                if not self.pending_cr and self.partial != self.last_redraw:
                    self.provision.observe(self.partial)
                self.activity.append(self.partial)
            self.partial = self.last_redraw = ""
            self.pending_cr = False
            if event.outcome == "RUN":
                self.activity.clear()
            elif event.name == self.provision.stage_name and self.provision.finished is None:
                self.provision.finished = time.monotonic()
                event = StageEvent(
                    event.name,
                    event.outcome,
                    event.elapsed or self.provision.finished - self.stage_started,
                )
        if event.outcome == "RUN":
            self.stage_started = time.monotonic()
            if self.provision is not None:
                self.provision.begin(event.name, self.stage_started)
            self.pytest_percent = None
            self.pytest_active = False
            self.pytest_failed = False
        for index, previous in enumerate(self.events):
            if previous.name == event.name and previous.outcome in {"WAIT", "RUN"}:
                self.events[index] = event
                break
        else:
            self.events.append(event)
        self.refresh()

    def output(self, chunk: bytes) -> None:
        """Display recent output or stream it in plain mode."""
        if self.live is None:
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
            return
        # Rich's four-Hz timer draws the latest state, even during quiet periods.
        # Stage transitions and cancellation still request immediate redraws.
        self.capture_activity(chunk)

    def capture_activity(self, chunk: bytes) -> None:
        """Assemble logical lines across arbitrary subprocess read boundaries."""
        for character in self.decoder.decode(chunk):
            if self.provision is not None and (
                character == "\r" or (character == "\n" and not self.pending_cr)
            ):
                if self.partial != self.last_redraw:
                    self.provision.observe(self.partial)
                self.last_redraw = self.partial if character == "\r" else ""
            if character == "\n":
                self.last_redraw = ""
            if self.pending_cr and character != "\n":
                self.partial = ""
            self.pending_cr = character == "\r"
            if character == "\n":
                self.observe_pytest(self.partial)
                self.activity.append(self.partial)
                self.partial = ""
            elif not self.pending_cr:
                if self.provision is None:
                    self.partial = (self.partial + character)[-160:]
                elif len(self.partial) < 512:
                    self.partial += character

        self.observe_pytest(self.partial)

    def observe_pytest(self, line: str) -> None:
        """Track standard pytest progress without clearing observed failures."""
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line)
        if clean.startswith("+ ") and re.search(r"(?:^|\s)-m\s+pytest(?:\s|$)", clean):
            self.pytest_active = True
        if not self.pytest_active:
            return
        percentage = re.fullmatch(
            r"(?:\S+\.py\s+)?[.FEsxX]+\s+"
            r"\[\s*(\d{1,3})%\]\s*"
            r"|\S+\.py::.+?\s+"
            r"(?:PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS|XFAILED|XPASSED)"
            r"\s+\[\s*(\d{1,3})%\]\s*",
            clean,
        )
        if percentage:
            value = int(percentage[1] or percentage[2])
            if 0 <= value <= 100:
                self.pytest_percent = max(self.pytest_percent or 0, value)
        progress = re.fullmatch(r"(?:\S+\.py\s+)?([.FEsxX]+)(?:\s+\[\s*\d+%\])?\s*", clean)
        if (
            progress
            and any(marker in progress[1] for marker in "FEX")
            or re.match(r"^\s*(?:FAILED|ERROR)\s+", clean)
            or re.search(r"\b[1-9]\d* (?:failed|errors?)\b", clean)
        ):
            self.pytest_failed = True

    def cancel(self) -> None:
        """Show cancellation while subprocess cleanup is in progress."""
        self.cancelling = True
        self.refresh()

    def activity_style(self) -> str:
        """Keep pytest activity green until a failure marker is observed."""
        if not self.pytest_active:
            return "dim"
        return "red" if self.pytest_failed else "green"

    def recent_lines(self) -> list[str]:
        """Include the unfinished line without treating chunks as new lines."""
        lines = list(self.activity)
        if self.partial:
            lines.append(self.partial)
        return lines[-6:]

    def close(self) -> None:
        """Restore the terminal before printing permanent results."""
        self.restore_keys()
        if self.live is not None:
            try:
                self.live.stop()
            except (OSError, RuntimeError, ValueError):
                pass
            finally:
                self.live = None
