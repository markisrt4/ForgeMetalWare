"""Render live execution activity without owning subprocess logs."""

from __future__ import annotations

import importlib
import os
import sys
import time
from collections import deque
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class StageEvent:
    """Describe a stage transition."""

    name: str
    outcome: str
    elapsed: float = 0.0


class LiveReport:
    """Display bounded recent activity in an interactive terminal."""

    def __init__(self, *, plain: bool = False) -> None:
        self.live: Any = None
        self.events: list[StageEvent] = []
        self.activity: deque[str] = deque(maxlen=4)
        self.started = time.monotonic()
        if plain or not sys.stdout.isatty() or os.environ.get("CI"):
            return
        if os.environ.get("TERM") == "dumb":
            return
        try:
            module = importlib.import_module("rich.live")
            self.live = module.Live("", refresh_per_second=4, transient=True)
            self.live.start()
        except (ImportError, OSError, RuntimeError, ValueError):
            self.live = None

    def refresh(self) -> None:
        """Refresh the display without interpreting subprocess markup."""
        if self.live is None:
            return
        try:
            module = importlib.import_module("rich.text")
            lines = [
                f"Forge CI | {time.monotonic() - self.started:.1f}s",
                "",
            ]
            lines.extend(
                f"{event.outcome:7} {event.name} ({event.elapsed:.2f}s)"
                for event in self.events[-15:]
            )
            lines.extend(["", "Recent activity:", *self.activity])
            self.live.update(module.Text("\n".join(lines)))
        except (OSError, RuntimeError, ValueError):
            self.close()

    def stage(self, event: StageEvent) -> None:
        """Record the latest stage state."""
        if self.events and self.events[-1].name == event.name:
            self.events[-1] = event
        else:
            self.events.append(event)
        self.refresh()

    def output(self, chunk: bytes) -> None:
        """Display recent output or stream it in plain mode."""
        if self.live is None:
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
            return
        self.activity.extend(
            line[:160] for line in chunk.decode("utf-8", errors="replace").splitlines()
        )
        self.refresh()

    def close(self) -> None:
        """Restore the terminal before printing permanent results."""
        if self.live is not None:
            live, self.live = self.live, None
            try:
                live.stop()
            except (OSError, RuntimeError, ValueError):
                pass
