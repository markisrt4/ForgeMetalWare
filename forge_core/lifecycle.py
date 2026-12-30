"""Presentation-only timing shared by local and hosted execution observers."""

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from forge_core import theme

plain_fallback = ContextVar("plain_fallback", default=False)


@dataclass(frozen=True)
class StageEvent:
    """Describe a stage transition."""

    name: str
    outcome: str
    elapsed: float = 0.0


class Timeline:
    """Track concurrent intervals independently and freeze finished durations."""

    def __init__(self) -> None:
        self.starts: dict[str, float] = {}
        self.finished: dict[str, float] = {}

    def transition(self, event: StageEvent, now: float) -> StageEvent:
        """Honor supplied timings and make repeated observations idempotent."""
        name = event.name
        if event.outcome == "RUN":
            self.finished.pop(name, None)
            self.starts.setdefault(name, now)
        elif event.outcome != "WAIT":
            elapsed = event.elapsed or self.elapsed(name, now)
            self.starts.pop(name, None)
            self.finished[name] = elapsed
            return StageEvent(name, event.outcome, elapsed)
        return event

    def elapsed(self, name: str, now: float) -> float:
        """Return observed seconds, including an active interval."""
        return self.finished.get(name, max(0.0, now - self.starts.get(name, now)))


def hosted_seconds(row: dict[str, Any]) -> float | None:
    """Use provider times only, never age a completed run without an end."""
    if row.get("status") not in ("completed", "in_progress"):
        return None
    try:
        start = datetime.fromisoformat(row.get("run_started_at") or row["started_at"])
        end = (
            datetime.fromisoformat(row.get("completed_at") or row["updated_at"])
            if row.get("status") == "completed"
            else datetime.now(UTC)
        )
        seconds = (end - start).total_seconds()
        return seconds if seconds >= 0 else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def stage_progress(outcomes: list[str]) -> dict[str, int]:
    """Count terminal observations without estimating work from elapsed time."""
    return {"completed": theme.completed_count(outcomes), "total": len(outcomes)}


def execution_state(status: int, outcomes: list[str]) -> str:
    """Describe an existing exit status without assigning one."""
    if status == 130:
        return "CANCELLED"
    if status:
        return "FAILED"
    return "PASSED WITH WARNINGS" if "WARN" in outcomes else "PASSED"


def operation_lines(observations: list[dict[str, Any]]) -> list[str]:
    """Render retained nested work without adding concurrent durations together."""
    lines = []
    for item in observations:
        fields = []
        for key in ("seconds", "lookup_seconds", "cache_seconds"):
            if isinstance(item.get(key), (float, int)):
                label = "" if key == "seconds" else key.removesuffix("_seconds") + " "
                fields.append(f"{label}{item[key]:.2f}s")
        for key in (
            "outcome",
            "workers",
            "allocated",
            "executed",
            "reused",
            "invalidated",
            "passed",
            "failures",
            "skipped",
            "disabled",
            "hits",
            "misses",
            "bypassed",
            "decision",
        ):
            if key in item:
                fields.append(f"{key}={item[key]}")
        if fields:
            lines.append(f"  {item.get('stage', 'operation')} · " + " · ".join(fields))
    return lines


@contextmanager
def live_session(live: Any) -> Iterator[Any]:
    """Restore a partially started terminal while leaving body failures untouched."""
    try:
        try:
            live.start(refresh=True)
        except (OSError, RuntimeError, ValueError):
            with suppress(Exception):
                live.stop()
            live = None
            token = plain_fallback.set(True)
            try:
                yield None
            finally:
                plain_fallback.reset(token)
        else:
            yield live
    finally:
        if live is not None:
            with suppress(Exception):
                live.stop()
