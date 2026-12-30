"""Responsive rendering for the shared execution dashboard."""

from __future__ import annotations

import importlib
import os
import re
import time
from collections import Counter
from typing import TYPE_CHECKING, Any

from forge_core import theme
from forge_core.lifecycle import stage_progress
from forge_core.live_progress import StageEvent

if TYPE_CHECKING:
    from forge_core.live_report import LiveReport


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
    short = name.rsplit(": ", 1)[-1]
    return name if advanced else STAGE_LABELS.get(short, short)


def grouped_stages(events: list[StageEvent]) -> dict[str, list[StageEvent]]:
    """Group observed stages without discarding their underlying history."""
    groups: dict[str, list[StageEvent]] = {}
    for event in events:
        name = event.name.rsplit(": ", 1)[-1]
        if name.startswith("Correction") or "corrections" in name.lower():
            phase = "Maintenance"
        elif name in {"Publication", "Commit", "Push"}:
            phase = "Publication"
        elif name in {"Dependency revisions", "Tool preflight", "Environment preflight"}:
            phase = "Environment"
        else:
            phase = "Qualification"
        groups.setdefault(phase, []).append(event)
    return {
        phase: groups[phase]
        for phase in ("Environment", "Maintenance", "Qualification", "Publication")
        if phase in groups
    }


def short_activity(line: str, advanced: bool = False) -> str:
    """Keep executable names visible on narrow terminals."""
    if line.startswith("+ "):
        executable, _, arguments = line[2:].partition(" ")
        return (
            "+ "
            + os.path.basename(executable)
            + (" " + arguments if advanced and arguments else "")
        )
    return line


def dashboard(self: LiveReport) -> Any:
    """Build a responsive dashboard from current execution state."""
    self.poll_keys()
    rich_text = importlib.import_module("rich.text").Text
    table = importlib.import_module("rich.table").Table
    panel = importlib.import_module("rich.panel").Panel
    group = importlib.import_module("rich.console").Group
    bar = importlib.import_module("rich.progress_bar").ProgressBar
    events = list(self.events)
    counts = Counter(event.outcome for event in events)
    completed = theme.completed_count(event.outcome for event in events)
    total = len(events)
    progress_events = [event for event in events if event.name in self.planned_names]
    progress = stage_progress([event.outcome for event in progress_events])
    progress_total, progress_completed = progress["total"], progress["completed"]
    progress_style = (
        theme.WARNING
        if self.cancelling or counts["CANCELLED"]
        else theme.ERROR
        if counts["FAIL"]
        else theme.SUCCESS
        if total and completed == total
        else theme.NAVIGATION
    )
    width, height = self.live.console.size if self.live is not None else (100, 40)
    narrow = width < 64 or height < 15
    now = time.monotonic()
    duration = self.duration()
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
            rows.append(rich_text(task.failure, style=f"bold {theme.ERROR}"))
        available = min(6, height - len(rows) - 4)
        if available > 0:
            recent = self.recent_lines()[-available:]
            rows.extend(rich_text(line, style=theme.SECONDARY) for line in recent)
        for row in rows:
            row.no_wrap = True
            row.overflow = "ellipsis"
        if height < 6 or width < 24:
            return rows[0]
        return panel(group(*rows), title="Provisioning", border_style=progress_style)
    heading = rich_text(
        (
            f"{progress_completed}/{progress_total}  "
            f"{100 * progress_completed // progress_total}% | {duration:.1f}s"
            if self.planned and progress_total
            else f"{completed} done | {duration:.1f}s"
        )
        if narrow
        else (
            f"{self.title} | {duration:.1f}s | "
            f"{theme.progress_label(progress_completed, progress_total)}"
            if self.planned and progress_total
            else f"{self.title} | {duration:.1f}s | {completed} completed"
        ),
        style=theme.PRIMARY,
        no_wrap=True,
        overflow="ellipsis",
    )
    grid = table(expand=True, box=None, pad_edge=False, show_header=False)
    grid.add_column("", no_wrap=True, width=1 if narrow and not self.advanced else None)
    grid.add_column("Stage", overflow="ellipsis", no_wrap=True)
    grid.add_column("", justify="right", no_wrap=True, width=7)
    styles = theme.STATUS_STYLES
    activity_height = min(10, max(3, height - len(events) - 10))
    visible_count = max(1, height - activity_height - 12)
    active_index = next(
        (index for index in range(total - 1, -1, -1) if events[index].outcome == "RUN"),
        max(0, completed - 1),
    )
    start = min(
        max(0, active_index - visible_count + 1),
        max(0, total - visible_count),
    )
    if self.history:
        start = 0
    if start and (not narrow or self.advanced or self.history):
        grid.add_row("", rich_text(f"{start} earlier stages retained", style=theme.SECONDARY), "")
    selected = events[start : start + visible_count]
    if narrow and not self.advanced and not self.history:
        selected = []
        for section, members in grouped_stages(events).items():
            if members and all(item.outcome in {"PASS", "CACHED PASS"} for item in members):
                selected.append(
                    StageEvent(
                        f"{section.title()} · {len(members)} stages",
                        "PASS",
                        sum(item.elapsed for item in members),
                    )
                )
            else:
                selected.extend(members)
        selected = selected[-max(1, height - 12) :]
    for event in selected:
        elapsed = event.elapsed
        if event.outcome == "RUN":
            elapsed = self.timeline.elapsed(event.name, now)
        grid.add_row(
            rich_text(
                {"PASS": "✓", "CACHED PASS": "↺", "FAIL": "✗", "RUN": "▶", "WAIT": "○"}.get(
                    event.outcome, event.outcome
                )
                + (f" {event.outcome}" if self.advanced else ""),
                style=styles.get(event.outcome, ""),
            ),
            rich_text(display_stage(event.name, self.advanced), style=theme.BODY),
            "-" if event.outcome == "WAIT" else f"{elapsed:.1f}s",
        )
    stats = rich_text(no_wrap=True, overflow="ellipsis")
    stats.append(f"✓ {counts['PASS']}  ", style=theme.SUCCESS)
    stats.append(f"! {counts['WARN']}  ", style=theme.WARNING)
    stats.append(f"✗ {counts['FAIL']}  ", style=theme.ERROR)
    stats.append(f"▶ {counts['RUN']}  ○ {counts['WAIT']}  ", style=theme.SECONDARY)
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
        if key in {"PASS", "WARN", "FAIL", "WAIT"}:
            continue
        if compact and (not counts[key] or key == "WAIT"):
            continue
        label = "CACHED" if compact and key == "CACHED PASS" else key
        stats.append(f"{counts[key]} {label}  ", style=styles[key])

    def activity_line(line: str) -> Any:
        style = theme.SECONDARY
        if re.search(r"\b(?:FAILED|ERROR)\s", line):
            style = theme.ERROR
        elif re.search(r"\bPASSED\s", line):
            style = theme.SUCCESS
        return rich_text(
            short_activity(line, self.advanced), style=style, no_wrap=True, overflow="ellipsis"
        )

    metrics = self.performance_latest
    performance = []
    if metrics:
        parts = []
        for key, label, scale, unit in (
            ("tree_cpu_percent", "Tree CPU", 1, "%"),
            ("available_bytes", "RAM avail", 1024**2, " MiB"),
            ("tree_rss_bytes", "Tree RSS", 1024**2, " MiB"),
            ("temperature_c", "Temp", 1, " C"),
        ):
            value = metrics.get(key)
            if isinstance(value, (int, float)):
                if narrow:
                    short = {"Tree CPU": "CPU", "RAM avail": "free", "Tree RSS": "RSS", "Temp": "T"}
                    parts.append(f"{short[label]} {value / scale:.0f}{unit.strip()}")
                else:
                    parts.append(f"{label} {value / scale:.1f}{unit}")
        if parts:
            if narrow:
                performance = [
                    rich_text(" ".join(parts[i : i + 2]), no_wrap=True, overflow="ellipsis")
                    for i in range(0, len(parts), 2)
                ]
            else:
                performance = [rich_text(" | ".join(parts), no_wrap=True, overflow="ellipsis")]

    work_lines = self.work.lines(now)
    performance[:0] = [
        rich_text(line, no_wrap=True, overflow="ellipsis") for line in work_lines
    ]
    recent = [line for line in self.recent_lines() if line.strip()]
    if narrow:
        active = events[active_index] if events else None
        status = display_stage(active.name, self.advanced) if active else ""
        if self.pytest_active:
            if self.pytest_reported is not None and self.pytest_total is not None:
                status = f"pytest {self.pytest_reported}/{self.pytest_total}"
                if self.pytest_percent is not None:
                    status += f" {self.pytest_percent}%"
            else:
                status = self.pytest_status()
        if active and active.outcome == "RUN":
            status += f" · {self.timeline.elapsed(active.name, now):.1f}s"
        if active and active.outcome != "RUN":
            status = f"{active.outcome} {status}"
        if self.native_progress:
            status = f"{status} | {self.native_progress}"
        if self.cancelling:
            status = "Cancelling..."
        current = rich_text(
            status,
            style=f"bold {theme.WARNING}" if self.cancelling else progress_style,
            no_wrap=True,
            overflow="ellipsis",
        )
        if height < 6 or width < 24:
            return current
        rows = [
            rich_text(
                self.title if len(self.title) < width else self.title.rsplit(" | ", 1)[-1],
                style=theme.PRIMARY,
                no_wrap=True,
                overflow="ellipsis",
            ),
            heading,
            current,
            stats,
        ]
        if height >= 12:
            available = max(1, height - 11)
            if len(performance) > available and available > 1 and metrics:
                rows.extend([*performance[: available - 1], performance[-1]])
            else:
                rows.extend(performance[:available])
            rows.append(grid)
        if height >= 9 and self.planned and progress_total:
            rows.insert(
                2,
                bar(
                    total=max(progress_total, 1),
                    completed=progress_completed,
                    complete_style=progress_style,
                    finished_style=progress_style,
                ),
            )
        if height >= 12 and self.pytest_active and self.pytest_percent is not None:
            rows.insert(
                4,
                bar(total=100, completed=self.pytest_percent, complete_style=progress_style),
            )
        if height >= 12:
            rows.append(activity_line(recent[-1] if recent else "Waiting for output..."))
            rows.append(
                rich_text(
                    "A: details | H: history | Ctrl+C",
                    style=theme.SECONDARY,
                    no_wrap=True,
                    overflow="ellipsis",
                )
            )
        return panel(
            group(*rows),
            title=rich_text("Forge CI", style=theme.TITLE),
            border_style=theme.BORDER,
        )
    activity = (
        group(*(activity_line(line) for line in recent[-max(1, activity_height - 2) :]))
        if recent
        else activity_line("Waiting for output...")
    )
    pytest_progress = [
        rich_text(
            self.pytest_status() if self.pytest_active else " ",
            style=theme.SECONDARY,
        ),
        bar(total=None, pulse=True, pulse_style=progress_style)
        if self.pytest_active
        else rich_text(" "),
    ]
    if self.pytest_active and self.pytest_percent is not None:
        pytest_progress = [
            rich_text(
                f"pytest {self.pytest_percent}%"
                if narrow
                else (f"{display_stage('pytest', self.advanced)}: {self.pytest_status()}"),
                style=theme.PRIMARY,
            ),
            bar(
                total=100,
                completed=self.pytest_percent,
                complete_style=progress_style,
                finished_style=progress_style,
            ),
        ]
    # Reserve the same viewport for active and inactive progress renderables.
    frame_height = (
        5
        + grid.row_count
        + activity_height
        + len(performance)
        + int(bool(self.planned and progress_total))
        + int(bool(self.native_progress))
        + (2 if self.show_pytest else 0)
    )
    return panel(
        group(
            heading,
            *(
                [
                    bar(
                        total=max(progress_total, 1),
                        completed=progress_completed,
                        complete_style=progress_style,
                    )
                ]
                if self.planned and progress_total
                else []
            ),
            stats,
            *performance,
            grid,
            *(
                [rich_text(self.native_progress, style=theme.PRIMARY)]
                if self.native_progress
                else []
            ),
            *(pytest_progress if self.show_pytest else []),
            panel(activity, title="Recent activity", height=activity_height),
            rich_text(
                "Cancelling... Ctrl+C to force termination"
                if self.cancelling
                else (
                    f"{'Advanced' if self.advanced else 'Standard'} | "
                    + ("A: details | H: history | " if self.input_fd is not None else "")
                    + "Ctrl+C to cancel"
                ),
                no_wrap=True,
                overflow="ellipsis",
                style=f"bold {theme.WARNING}" if self.cancelling else theme.SECONDARY,
            ),
        ),
        title=rich_text("Forge CI", style=theme.TITLE),
        border_style=theme.BORDER,
        height=frame_height,
    )
