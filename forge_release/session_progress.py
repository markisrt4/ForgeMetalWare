"""Presentation-only release progress. No stage here authorizes or skips work."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from typing import TYPE_CHECKING

from forge_core.ecosystem import Record
from forge_core.lifecycle import StageEvent, Timeline, release_outcome
from forge_core.redaction import sanitize
from forge_release.consumer_view import ConsumerView

if TYPE_CHECKING:
    from forge_release.release_status import ReleaseStatus

current: ContextVar[Progress | None] = ContextVar("release_progress", default=None)


class Progress:
    """One monotonic clock and stage history spanning successive decisions."""

    def __init__(self, display: ReleaseStatus | None, started: float, saved: Record) -> None:
        self.consumers = ConsumerView([])
        self.display = display
        self.started = started - saved.get("elapsed", 0.0)
        self.timeline = Timeline()
        self.stages: dict[str, str] = {}
        self.activity = ""
        self.action = ""
        self.state = "running"
        self.timeline.starts["Discovery"] = started
        if display:
            display.started = self.started
            display.progress = self

    def mark(self, name: str, state: str = "RUN") -> None:
        """A transition reflects only an observation in the current operation."""
        now = time.monotonic()
        if state == "RUN" and self.activity and self.activity != name:
            self.stages[self.activity] = "WAIT"
            self.timeline.starts.pop(self.activity, None)
        self.timeline.transition(StageEvent(name, state), now)
        self.stages[name] = state
        if state == "RUN":
            self.activity = name
            self.action = ""
        elif self.activity == name:
            self.activity = ""

    def report(self) -> Record:
        now = time.monotonic()
        return {
            "state": self.state,
            "elapsed": round(now - self.started, 3),
            "activity": self.activity,
            "stages": [
                {
                    "name": name,
                    "state": state,
                    "elapsed": round(self.timeline.elapsed(name, now), 3),
                }
                for name, state in self.stages.copy().items()
            ],
            "recommended_action": sanitize(self.action),
            "consumers": self.consumers.report(),
        }

    def finish(self, result: Record) -> Record:
        self.state = result.get("state", "unknown")
        outcome = release_outcome(self.state)
        if self.activity:
            status = {"verified": "PASS", "failed": "FAIL"}.get(self.state, "WAIT")
            self.mark(self.activity, status)
        self.action = str(
            result.get("recovery")
            or (
                ""
                if self.state == "verified"
                else "Inspect the failed stage and repeat release."
                if self.state == "failed"
                else "Repeat release to reconcile existing work."
                if self.state == "pending"
                else outcome.action
            )
        )
        if self.consumers.rows and result.get("consumers"):
            for row in result["consumers"]:
                item = row["consumer"]
                existing = self.consumers.rows.get(item["repository"])
                if existing and existing["state"] == "waiting":
                    self.consumers.update(item, row["state"], reused=row["state"] == "verified")
        warnings = [
            row
            for row in self.consumers.rows.values()
            if row["policy"] == "advisory" and row["state"] in ("failed", "unavailable")
        ]
        if warnings and not self.action:
            self.action = "Review advisory consumer failures before downstream adoption."
        return dict(result, session=self.report())

    @contextmanager
    def operation(self) -> Iterator[None]:
        """Release terminal ownership for each prompt, retaining one presentation model."""
        token = current.set(self)
        try:
            with self.display.lifecycle() if self.display else nullcontext():
                yield
        finally:
            current.reset(token)


def stage(name: str, state: str = "RUN") -> None:
    """Publish progress only while executing a release session."""
    progress = current.get()
    if progress:
        progress.mark(name, state)
