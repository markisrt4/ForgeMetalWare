"""Bounded worker observations, independent of scheduling and rendering."""

import json
import os
import re
import time
from contextlib import suppress
from threading import Lock, current_thread

from forge_core.lifecycle import StageEvent, Timeline
from forge_core.redaction import sanitize


class WorkActivity:
    """Separate observed assignments from configured concurrency."""

    def __init__(self) -> None:
        self.lock = Lock()
        self.clock = Timeline()
        self.active: dict[str, str] = {}
        self.remote: list[str] = []
        self.last = ""
        self.operation = ""
        self.done = 0
        self.total: int | None = None
        self.cache = ""
        self.allocation = ""

    def begin(self, operation: str, workers: int, total: int | None = None) -> None:
        """Start a nested operation with a known capacity."""
        with self.lock:
            self.remote = []
            self.operation = operation
            self.clock = Timeline()
            self.clock.transition(StageEvent(operation, "RUN"), time.monotonic())
            self.allocation = f"{workers} allocated"
            self.total, self.done = total, 0
            self.last = self.cache = ""
            self.active.clear()

    def assignment(self, item: str | None) -> None:
        """Observe work from inside an actual executor thread."""
        key = current_thread().name
        with self.lock:
            if item is not None:
                self.active[key] = sanitize(item)[:120]
            elif key in self.active:
                self.last = f"{key} · {self.active.pop(key)}"
                self.done += 1
        if os.getenv("FORGE_TERMINAL_OWNER") or os.getenv("FORGE_STAGE_STREAM") == "1":
            with suppress(OSError, ValueError):
                snapshot = json.dumps({"work": self.lines(time.monotonic())})
                print("Forge live " + snapshot, flush=True)

    def receive(self, lines: object) -> None:
        """Keep streamed work independent of concurrent resource measurements."""
        if isinstance(lines, list):
            received = [
                " ".join(sanitize(line).split())[:180]
                for line in lines[:6]
                if isinstance(line, str)
            ]

            with self.lock:
                if len(received) == 1 and re.match(r"gw[0-9]+ ", received[0]):
                    worker = received[0].partition(" ")[0]
                    previous = [
                        row
                        for row in self.remote
                        if row.startswith("gw") and row.partition(" ")[0] != worker
                    ]
                    self.remote = [*received, *previous[:5]]
                else:
                    self.remote = received

    def observe(self, line: str) -> None:
        """Accept explicit build counters and scheduling diagnostics only."""
        if match := re.match(r"Native (build|analysis|ctest) .*? allocated=(\d{1,8})\b", line):
            self.begin(match[1], int(match[2]))
        elif match := re.match(r"\[(\d{1,9})/(\d{1,9})\]\s+(.+)", line):
            done, total = int(match[1]), int(match[2])
            if self.operation == "build" and 0 <= done <= total and total:
                self.done, self.total = done, total
                self.last = sanitize(match[3])[:120]
        elif match := re.match(r"\[\s*\d{1,3}%\]\s+Building (.+)", line):
            self.last = sanitize(match[1])[:120]
        elif line.startswith("clang-tidy ") and " cached in " in line:
            self.remote = []
            self.cache = sanitize(line)[:160]
            self.operation = self.allocation = self.last = ""

    def lines(self, now: float) -> list[str]:
        """Return a stable snapshot with no inferred worker identities."""
        with self.lock:
            if self.remote:
                return self.remote
            lines = []
            if self.operation:
                elapsed = self.clock.elapsed(self.operation, now)
                count = f"{self.done}/{self.total}" if self.total is not None else "…"
                lines.append(f"{self.operation} {count} · {elapsed:.1f}s · {self.allocation}")
            if self.cache:
                lines.append(self.cache)
            if self.active:
                for worker, item in list(self.active.items())[:4]:
                    label = worker.removeprefix("ThreadPoolExecutor-")
                    lines.append(f"{label} · {item}")
            elif self.last:
                lines.append(self.last)
            return lines
