"""Render live execution activity without owning subprocess logs."""

from __future__ import annotations

import importlib
import json
import os
import select
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from threading import Lock
from typing import Any

from forge_core.diagnostics import hidden_activity
from forge_core.lifecycle import Timeline, plain_fallback
from forge_core.live_layout import STAGE_LABELS, dashboard, display_stage
from forge_core.live_progress import LiveProgress, StageEvent
from forge_core.redaction import sanitize
from forge_core.work_activity import WorkActivity

__all__ = ["STAGE_LABELS", "LiveProgress", "LiveReport", "StageEvent", "display_stage"]

active_report: ContextVar[LiveReport | None] = ContextVar("active_report", default=None)

terminal_stream: ContextVar[bool] = ContextVar("terminal_stream", default=False)


class LiveReport(LiveProgress):
    """Display bounded recent activity in an interactive terminal."""

    def __init__(
        self,
        *,
        plain: bool = False,
        stages: list[str] | None = None,
        title: str = "Validation",
        show_pytest: bool = True,
        provisioning: bool = False,
        passive: bool = False,
    ) -> None:
        super().__init__(stages, provisioning)
        self.performance_latest: dict[str, Any] = {}
        self.performance_records: list[dict[str, Any]] = []
        self.performance_stage = ""
        self.performance_generation = 0
        self.performance_lock = Lock()
        self.passive = passive
        self.forward_progress = not passive and terminal_stream.get()
        self.parent = None if passive else active_report.get()
        self.live: Any = None
        self.protocol_tail = b""
        self.input_fd: int | None = None
        self.input_settings: Any = None
        self.title = title
        self.diagnostic_log: str | None = None
        self.planned = bool(stages)
        self.planned_names = set(stages or [])
        self.finalized = False
        self.revalidating = False
        self.history = False
        self.timeline = Timeline()
        self.stage_work: dict[str, WorkActivity] = {}
        self.stage_times = self.timeline.starts
        self.finished: float | None = None
        self.show_pytest = show_pytest
        self.advanced = os.environ.get("FORGE_CI_DISPLAY", "standard") == "advanced"
        self.stage_started = self.started = time.monotonic()
        if passive:
            return
        if self.parent is not None:
            self.live = self.parent.live
            self.parent.phase("Provisioning" if provisioning else title.split(" | ")[-1])
            if stages:
                self.parent.plan(stages)
            return
        if stages and (os.getenv("FORGE_STAGE_STREAM") == "1" or os.getenv("FORGE_TERMINAL_OWNER")):
            self.plan(stages)
        if (
            plain
            or plain_fallback.get()
            or os.getenv("FORGE_STAGE_STREAM") == "1"
            or os.getenv("FORGE_TERMINAL_OWNER")
        ):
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
                if sum(key in b"hH" for key in keys) % 2:
                    self.history = not self.history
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
        """Render the current shared execution state."""
        return dashboard(self)

    def refresh(self) -> None:
        """Refresh the display without interpreting subprocess markup."""
        if self.parent is not None:
            self.parent.refresh()
            return
        if self.live is not None and not self.passive:
            try:
                self.live.refresh()
            except (OSError, RuntimeError, ValueError):
                self.close()

    def phase(self, label: str) -> None:
        """Update the owning dashboard without counting a wrapper stage."""
        if self.parent is not None:
            self.parent.phase(label)
            return
        self.revalidating = label == "Revalidation"
        self.title = f"{self.title.split(' | ')[0]} | {label}"
        self.refresh()

    def plan(self, stages: list[str]) -> None:
        """Register pending stages before executing a qualification batch."""
        if self.parent is not None:
            self.parent.plan(stages)
            return
        if not self.passive and (
            os.getenv("FORGE_STAGE_STREAM") == "1" or os.getenv("FORGE_TERMINAL_OWNER")
        ):
            print("FORGE_PLAN " + json.dumps(stages), flush=True)
        for name in stages:
            if self.revalidating:
                self.timeline.finished.pop(name, None)
                self.events = [event for event in self.events if event.name != name]
            if not any(event.name == name for event in self.events):
                self.events.append(StageEvent(name, "WAIT"))
        self.planned = bool(stages)
        self.planned_names = set(stages)
        self.refresh()

    def stage(self, event: StageEvent) -> None:
        """Record a stage transition and preserve planned stage order."""
        now = time.monotonic()
        event = self.timeline.transition(event, now)
        if event.outcome == "RUN":
            self.cancelling = False
            self.work = self.stage_work.setdefault(event.name, WorkActivity())
        elif event.outcome == "CANCELLED":
            self.cancelling = False
        if event.outcome not in {"WAIT", "RUN"}:
            finished = self.stage_work.pop(event.name, None)
            if finished is not None:
                if finished.operation in finished.clock.starts:
                    finished.clock.transition(StageEvent(finished.operation, event.outcome), now)
                finished.remote = []
                if finished is self.work and self.stage_work:
                    self.work = next(reversed(self.stage_work.values()))
        with self.performance_lock:
            if event.outcome == "RUN":
                self.performance_generation += 1
                self.performance_stage = event.name
                self.performance_latest = {}
            elif event.name == self.performance_stage and event.outcome != "WAIT":
                self.performance_stage = next(reversed(self.stage_work), event.name)
                self.performance_generation += 1
                self.performance_latest = {}
        if self.parent is not None:
            self.parent.stage(event)
            if self.provision is None:
                return
        if (
            not self.passive
            and self.parent is None
            and (os.getenv("FORGE_STAGE_STREAM") == "1" or os.getenv("FORGE_TERMINAL_OWNER"))
        ):
            print(
                "FORGE_STAGE " + json.dumps([event.name, event.outcome, event.elapsed]), flush=True
            )
        if self.provision is not None:
            self.partial += self.decoder.decode(b"", final=True)
            self.decoder.reset()
            if self.partial:
                if not self.pending_cr and self.partial != self.last_redraw:
                    self.provision.observe(self.partial)
                if not hidden_activity(self.partial):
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
        if event.outcome == "FAIL":
            self.observe_error(self.partial)
            self.failure_details[event.name] = (
                self.error_excerpt or "Inspect the full diagnostic log."
            )
        if event.outcome == "RUN":
            if self.revalidating:
                self.failure_details.pop(event.name, None)
            self.error_excerpt = ""
            self.stage_started = self.stage_times[event.name]
            if self.provision is not None:
                self.provision.begin(event.name, self.stage_started)
            self.pytest_percent = None
            self.pytest_total = None
            self.pytest_reported = None
            self.pytest_completed.clear()
            self.pytest_workers = None
            self.pytest_active = False
            self.pytest_failed = False
            self.native_progress = ""
        for index, previous in enumerate(self.events):
            if previous.name == event.name and (
                self.revalidating or previous.outcome in {"WAIT", "RUN"}
            ):
                self.events[index] = event
                break
        else:
            self.events.append(event)
        self.refresh()

    def maintenance(self, message: str) -> None:
        """Keep maintenance events visible in interactive and redirected reports."""
        if self.parent is not None:
            self.parent.maintenance(message)
            return
        if self.live is None:
            print(message, flush=True)
        else:
            self.capture_activity((message + "\n").encode())
            self.refresh()

    def performance_sink(self) -> Callable[[str], None]:
        """Bind live observations to the current stage without terminal I/O."""
        with self.performance_lock:
            generation = self.performance_generation
        parent_sink = self.parent.performance_sink() if self.parent is not None else None

        def receive(message: str) -> None:
            if not message.startswith("Forge live "):
                return
            try:
                data = json.loads(message.removeprefix("Forge live "))
            except ValueError:
                return
            with self.performance_lock:
                if not isinstance(data, dict) or generation != self.performance_generation:
                    return
                self.performance_latest = data
            if parent_sink is not None:
                parent_sink(message)
            elif os.getenv("FORGE_TERMINAL_OWNER"):
                print(message, flush=True)

        return receive

    def performance(self, message: str) -> None:
        """Receive telemetry separately from subprocess output decoding."""
        if message.startswith(("Forge live ", "Forge peaks ")):
            _, _, payload = message.partition(" ")
            kind, _, payload = payload.partition(" ")
            try:
                data = json.loads(payload)
            except ValueError:
                return
            if not isinstance(data, dict):
                return
            if kind == "live":
                work = data.get("work")
                if isinstance(work, list):
                    self.work.receive(work)
                else:
                    self.performance_latest = data
            elif len(self.performance_records) < 1024:
                self.performance_records.append({"stage": self.performance_stage, "report": data})
        if self.parent is not None:
            self.parent.performance(message)
        elif self.live is None and not self.passive:
            print(message, flush=True)
        elif message.startswith("Forge telemetry unavailable"):
            self.activity.append(message)

    def plain_output(self, chunk: bytes) -> bytes:
        """Consume progress even when a plain parent follows a streamed child."""
        if os.getenv("FORGE_STAGE_STREAM") == "1" or os.getenv("FORGE_DEBUG_PROGRESS") == "1":
            return chunk
        data = self.protocol_tail + chunk
        self.protocol_tail = b""
        marker = b"\x1eFORGE_TEST "
        if b"\x1e" not in data and b"FORGE_TEST " not in data:
            return data
        visible = bytearray()
        for line in data.splitlines(keepends=True):
            prefix, sentinel, record = line.partition(b"\x1e")
            if not sentinel and line.startswith(b"FORGE_TEST "):
                prefix, sentinel, record = b"", b"\x1e", line
            tail = sentinel + record
            if sentinel and (tail.startswith(marker) or marker.startswith(tail)):
                visible.extend(prefix)
                if tail.endswith(b"\n"):
                    self.capture_activity(tail)
                    if self.forward_progress:
                        visible.extend(tail)
                else:
                    self.protocol_tail = tail
            else:
                visible.extend(line)
        return bytes(visible)

    def output(self, chunk: bytes) -> None:
        """Display recent output or stream it in plain mode."""
        if self.parent is not None:
            if self.provision is not None:
                self.capture_activity(chunk)
            self.parent.output(chunk)
            return
        if self.live is None:
            visible = self.plain_output(chunk)
            if visible:
                sys.stdout.buffer.write(visible)
                sys.stdout.buffer.flush()
            return
        # Rich's four-Hz timer draws the latest state, even during quiet periods.
        # Stage transitions and cancellation still request immediate redraws.
        self.capture_activity(chunk)

    def activity_owner(self) -> LiveReport:
        """Resolve the renderer that actually receives nested output."""
        return self.parent.activity_owner() if self.parent is not None else self

    def duration(self) -> float:
        """Measure wall time independently of overlapping stage intervals."""
        end = self.finished if self.finished is not None else time.monotonic()
        return max(0.0, end - self.started)

    def cancel(self) -> None:
        """Show cancellation while subprocess cleanup is in progress."""
        if self.parent is not None:
            self.parent.cancel()
            return
        self.cancelling = True
        self.refresh()

    def close(self) -> None:
        """Restore the terminal before printing permanent results."""
        if self.finished is None:
            self.finished = time.monotonic()
        if self.parent is not None:
            self.live = None
            return
        self.restore_keys()
        if self.live is not None:
            live = self.live
            final_view = None
            try:
                if self.events and not self.finalized:
                    with suppress(Exception):
                        final_view = self.dashboard()
            finally:
                self.live = None
                with suppress(Exception):
                    live.stop()
            if not self.finalized and self.events:
                self.finalized = True
                with suppress(Exception):
                    if final_view is not None:
                        live.console.print(final_view)
                    if self.advanced or self.history:
                        for event in self.events:
                            label = display_stage(event.name, False)
                            live.console.print(
                                sanitize(f"{event.outcome:12} {label}  {event.elapsed:.2f}s"),
                                markup=False,
                            )
            for name, detail in self.failure_details.items():
                print(f"Failed stage: {sanitize(name)}\n  {detail}", file=sys.stderr)
            self.failure_details.clear()
