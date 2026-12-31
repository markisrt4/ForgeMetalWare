"""Read-only product dependency graph for the release session and its summaries."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from forge_core import theme
from forge_core.ecosystem import Record
from forge_core.lifecycle import StageEvent, Timeline
from forge_core.redaction import sanitize

if TYPE_CHECKING:
    from rich.text import Text


def relation(item: Record) -> str:
    """Preserve all affected parents, including diamonds and ignored paths."""
    kind = "direct" if item["direct"] else "transitive"
    return f"{kind} via {', '.join(item['via'])}"


class ConsumerView:
    """Project only policy, identity and observed results, never dispatch data."""

    def __init__(self, items: list[Record]) -> None:
        self.rows: dict[str, Record] = {}
        self.timeline = Timeline()
        for item in items:
            self.update(item, "waiting")

    def update(self, item: Record, state: str, *, reused: bool = False) -> None:
        key = item["repository"]
        self.rows[key] = {
            **{k: item[k] for k in ("repository", "policy", "direct", "via")},
            "revision": item.get("revision"),
            "state": state,
            "reused": reused,
        }
        if state != "waiting":
            outcome = {
                "running": "RUN",
                "failed": "FAIL",
                "unavailable": "FAIL",
                "verified": "PASS",
            }.get(state, "SKIP")
            self.timeline.transition(StageEvent(key, outcome), time.monotonic())

    def report(self) -> list[Record]:
        now = time.monotonic()
        return [
            dict(row, elapsed=round(self.timeline.elapsed(key, now), 3))
            for key, row in self.rows.copy().items()
        ]


def graph(rows: list[Record], *, limit: int | None = None) -> Text:
    """Prioritize active work and blockers in a bounded viewport."""
    from rich.text import Text

    active = [r for r in rows if r["policy"] in ("required", "advisory")]
    done = sum(r["state"] in ("verified", "failed", "unavailable") for r in active)
    title = theme.progress_label(done, len(active)) if active else "no active gates"
    text = Text(f"Downstream  {title}", style=theme.PRIMARY)
    shown = rows
    if limit is not None:
        priority = {"running": 0, "failed": 1, "unavailable": 1, "waiting": 2}
        shown = sorted(rows, key=lambda row: priority.get(row["state"], 3))[:limit]
    for row in shown:
        state = row["state"]
        failed = state in ("failed", "unavailable")
        blocked = failed and row["policy"] == "required"
        style = theme.ERROR if blocked else theme.WARNING if failed else theme.BODY
        if state == "verified":
            style = theme.SUCCESS
        elif state == "running":
            style = theme.PRIMARY
        result = "BLOCKED " + state if blocked else state
        if row.get("reused"):
            result += " (cached)"
        elif row.get("elapsed"):
            result += f" {row['elapsed']:.1f}s"
        text.append("\n" + sanitize(row["repository"].split("/")[-1]), style=style)
        text.append(f" · {row['policy']} · {result}", style=style)
        if limit is None:
            revision = row.get("revision")
            suffix = f" @ {revision[:12]}" if revision else ""
            text.append("\n  " + sanitize(relation(row) + suffix), style=theme.SECONDARY)
    if len(rows) > len(shown):
        text.append(f"\n+{len(rows) - len(shown)} more", style=theme.SECONDARY)
    return text
