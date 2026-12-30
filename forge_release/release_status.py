"""Render release lifecycle and observed GitHub jobs without changing release decisions."""

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

from forge_core import theme
from forge_core.ecosystem import Record
from forge_core.redaction import sanitize
from forge_release.provider import Provider

STYLES = theme.STATUS_STYLES
LABELS = {
    "self-quality.yml": "Hosted self-quality",
    "native-certification.yml": "Native certification",
    "package-release.yml": "Package, publish and certify",
    "resume-release.yml": "Release certification recovery",
}


def label(name: str) -> str:
    """Translate known workflow files into release phase names."""
    return LABELS.get(name, name)


def outcome(row: Record) -> str:
    """Distinguish queued, running, successful and unsuccessful provider states."""
    if row.get("status") == "completed":
        return {"success": "PASS", "skipped": "SKIP"}.get(str(row.get("conclusion")), "FAIL")
    return "RUN" if row.get("status") == "in_progress" else "WAIT"


def safe(value: object) -> str:
    """Keep provider-controlled text literal, single-line and bounded."""
    return " ".join(sanitize(str(value)).split())[:240]


class ReleaseStatus:
    """Track only presentation state; the release engine remains the authority."""

    def __init__(self, console: Console, repository: str, revision: str, version: str = "") -> None:
        self.console = console
        self.repository = repository
        self.revision = revision
        self.version = version
        self.phases: dict[str, str] = {}
        self.runs: dict[int, Record] = {}
        self.jobs: dict[int, list[Record]] = {}
        self.warnings: dict[int, str] = {}
        self.failures: dict[int, list[str]] = {}
        self.active_phase = ""
        self.hidden_runs = 0
        self.consumers: dict[str, Record] = {}
        self.live: Live | None = None
        self.started = time.monotonic()
        self.updated: float | None = None

    @classmethod
    def create(
        cls, plain: bool, repository: str, revision: str, version: str = ""
    ) -> "ReleaseStatus | None":
        """Leave JSON, CI and noninteractive modes untouched."""
        if (
            plain
            or os.getenv("FORGE_TERMINAL_OWNER")
            or not sys.stdout.isatty()
            or os.getenv("TERM") == "dumb"
            or any(os.getenv(key, "").lower() in {"1", "true"} for key in ("CI", "GITHUB_ACTIONS"))
        ):
            return None
        return cls(Console(), repository, revision, version)

    def mark(self, phase: str, state: str) -> None:
        """Record a verified lifecycle transition from the release engine."""
        self.phases[phase] = state
        if state == "RUN":
            self.active_phase = phase
            self.reset_observations()

    def announce(self) -> None:
        """Show checkpoints outside hosted polling (no nested live displays)."""
        if self.live is not None:
            self.live.refresh()
        else:
            self.console.print(self.render())

    def observe(self, provider: Provider, observations: list[Record]) -> None:
        """Read live job details; unavailable diagnostics never change gate outcomes."""
        # Prioritize active/failed runs; keep supplemental reads bounded.
        ordered = sorted(observations, key=lambda run: outcome(run) in {"PASS", "SKIP"})
        selected = ordered[:6]
        self.hidden_runs = len(observations) - len(selected)
        previous_runs = self.runs
        self.runs = {int(run["id"]): run for run in selected}
        for run in selected:
            number = int(run["id"])
            previous = previous_runs.get(number)
            if previous and previous.get("run_attempt") != run.get("run_attempt"):
                self.jobs.pop(number, None)
                self.warnings.pop(number, None)
                self.failures.pop(number, None)
            if (
                previous
                and previous.get("status") == "completed"
                and previous.get("run_attempt") == run.get("run_attempt")
                and number not in self.warnings
            ):
                continue
            try:
                self.jobs[number] = provider.jobs(number)
                self.warnings.pop(number, None)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                self.warnings[number] = "Job details unavailable: " + safe(exc)
            if outcome(run) == "FAIL" and number not in self.failures:
                try:
                    self.failures[number] = [
                        safe(line)
                        for line in provider.logs(number, diagnostic=True).splitlines()[:3]
                    ] or ["No error excerpt available; inspect the workflow run."]
                except (OSError, ValueError, subprocess.SubprocessError):
                    self.failures[number] = ["Failure logs unavailable; inspect the workflow run."]
        self.updated = time.monotonic()

    def observe_consumers(self, provider: Provider, original_run: int) -> None:
        """Show recently observed consumer runs without treating them as gate evidence."""
        prefix = f"release-{original_run}-"
        try:
            anchor = provider.run(original_run)
            rows = provider.history("ruff-quality.yml", anchor["created_at"])
            for run in sorted(rows, key=lambda row: int(row["id"])):
                parts = str(run.get("display_title", "")).split(" / ")
                if len(parts) != 5 or parts[0] != "Forge CI":
                    continue
                _, repo, branch, sha, request = parts
                if (
                    request != f"{prefix}{repo}-{sha}"
                    or not branch
                    or run.get("event") != "workflow_dispatch"
                    or run.get("head_branch") != "main"
                    or run.get("repository", {}).get("full_name") != self.repository
                    or run.get("head_repository", {}).get("full_name") != self.repository
                ):
                    continue
                previous = self.consumers.get(repo)
                if previous is None or int(run["id"]) >= int(previous["id"]):
                    self.consumers[repo] = run
        except (OSError, ValueError, TypeError, KeyError):
            return

    def render(self) -> Panel:
        """Show job/step progress rather than a guessed time-based percentage."""
        now = time.monotonic()
        body = Text(style=theme.BODY)
        body.append(safe(self.repository) + "\n", style=theme.PUBLISHED)
        if self.revision:
            body.append(f"Candidate: {safe(self.revision[:12])}\n", style=theme.SECONDARY)
        updated = (
            "awaiting first observation"
            if self.updated is None
            else f"{now - self.updated:.0f}s ago"
        )
        body.append(
            f"Elapsed {now - self.started:.0f}s | Updated {updated}\n", style=theme.SECONDARY
        )
        if self.phases:
            done_phases = theme.completed_count(self.phases.values())
            body.append(
                f"Progress: {theme.progress_label(done_phases, len(self.phases))} phases\n",
                style=theme.PRIMARY,
            )
        for number, run in self.runs.items():
            state = outcome(run)
            if state == "SKIP":
                state = "FAIL"  # A skipped workflow cannot qualify a release.
            jobs = self.jobs.get(number, [])
            done = sum(job.get("status") == "completed" for job in jobs)
            name = label(str(run.get("path", "")).rsplit("/", 1)[-1]) or str(
                run.get("name", "Workflow")
            )
            body.append(f"\n\n{state} {safe(name)}", style=STYLES[state])
            body.append(f"  #{number}  ", style=theme.PUBLISHED)
            body.append(
                f"{done}/{len(jobs)} jobs" if jobs else "No job details yet", style=theme.SECONDARY
            )
            # The currently running or failed jobs are the useful ones on a small screen.
            ordered_jobs = sorted(jobs, key=lambda job: outcome(job) in {"PASS", "SKIP"})
            for job in ordered_jobs[:8]:
                job_state = outcome(job)
                steps = job.get("steps") or []
                completed = sum(step.get("status") == "completed" for step in steps)
                relevant = [
                    step
                    for step in steps
                    if outcome(step) == ("FAIL" if job_state == "FAIL" else "RUN")
                ]
                body.append(f"\n  {job_state:4} ", style=STYLES[job_state])
                body.append(safe(job.get("name", "Job")))
                if steps:
                    body.append(f"  {completed}/{len(steps)} steps", style=theme.SECONDARY)
                if relevant:
                    body.append(
                        "\n    " + safe(relevant[0].get("name", "Step")), style=STYLES[job_state]
                    )
            if len(jobs) > 8:
                body.append(f"\n  +{len(jobs) - 8} more jobs", style=theme.SECONDARY)
            if warning := self.warnings.get(number):
                body.append("\n  " + warning, style=theme.WARNING)
            for line in self.failures.get(number, []):
                body.append("\n  " + line, style=theme.ERROR)
            if run.get("html_url"):
                body.append("\n  " + safe(run["html_url"]), style=theme.NAVIGATION)
        if self.consumers:
            body.append("\n\nObserved consumer runs", style=theme.PRIMARY)
            for repo, run in sorted(self.consumers.items()):
                state = outcome(run)
                body.append(f"\n{state:4} ", style=STYLES[state])
                body.append(f"{safe(repo)}  #{run['id']}")
        if self.runs and any(run.get("status") != "completed" for run in self.runs.values()):
            body.append("\nCtrl+C stops watching (workflow continues)", style=theme.SECONDARY)
        if self.hidden_runs:
            body.append(f"\n+{self.hidden_runs} additional monitored runs", style=theme.SECONDARY)
        if self.phases:
            body.append("\n\nRelease phases", style=theme.PRIMARY)
        for phase, state in self.phases.items():
            body.append(f"\n{state:4} ", style=STYLES.get(state, theme.SECONDARY))
            body.append(label(phase), style=theme.PRIMARY if state == "RUN" else theme.BODY)
        title = Text(
            "Forge Release" + (f" · {self.version}" if self.version else ""), style=theme.TITLE
        )
        return Panel(body, title=title, border_style=theme.BORDER)

    def announce_failures(self) -> None:
        """Keep causal workflow diagnostics visible after the live display closes."""
        for number, run in self.runs.items():
            if outcome(run) not in {"FAIL", "SKIP"}:
                continue
            body = Text(style=theme.BODY)
            body.append(f"Workflow #{number}: {safe(run.get('path', 'Unknown'))}\n")
            body.append(f"Conclusion: {safe(run.get('conclusion'))}", style=theme.ERROR)
            for job in self.jobs.get(number, []):
                if outcome(job) != "FAIL":
                    continue
                body.append(f"\nJob: {safe(job.get('name', 'Unknown'))}", style=theme.ERROR)
                for step in job.get("steps") or []:
                    if outcome(step) == "FAIL":
                        body.append(f"\n  Step: {safe(step.get('name', 'Unknown'))}")
            for line in self.failures.get(number, []):
                body.append("\n" + line, style=theme.ERROR)
            if warning := self.warnings.get(number):
                body.append("\n" + warning, style=theme.WARNING)
            if url := run.get("html_url"):
                body.append("\n" + safe(url), style=theme.NAVIGATION)
            self.console.print(Panel(body, title="Workflow failure", border_style=theme.ERROR))

    def reset_observations(self) -> None:
        """Clear earlier workflow details when starting a different phase."""
        self.runs.clear()
        self.consumers.clear()
        self.jobs.clear()
        self.warnings.clear()
        self.failures.clear()
        self.updated = None
        self.hidden_runs = 0

    @contextmanager
    def watching(self) -> Iterator[None]:
        """Restore the terminal and keep the final observed frame visible."""
        if self.live is not None:
            yield
            return
        self.reset_observations()
        with self.lifecycle():
            yield

    @contextmanager
    def lifecycle(self) -> Iterator[None]:
        """Own a single terminal display across all release phases."""
        from forge_core.terminal import dashboard, enabled

        if enabled():
            try:
                with dashboard("Forge Release", self.render) as live:
                    self.live = live
                    yield
            finally:
                self.live = None
                self.announce()
                self.announce_failures()
            return
        screen = bool(os.getenv("TERMUX_VERSION")) or sys.platform == "android"
        with Live(
            get_renderable=self.render,
            console=self.console,
            refresh_per_second=2,
            transient=False,
            screen=screen,
            vertical_overflow="ellipsis",
        ) as live:
            self.live = live
            try:
                yield
            finally:
                self.live = None
        if screen:
            self.announce()
        self.announce_failures()
