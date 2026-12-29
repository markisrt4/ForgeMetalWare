"""One terminal owner with a persistent, byte-for-byte child transcript."""

import json
import os
import re
import signal
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path

from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.table import Table
from rich.text import Text

from forge_core.diagnostics import hidden_activity
from forge_core.live_report import LiveReport, StageEvent, terminal_stream
from forge_core.redaction import sanitize

_active: ContextVar[Live | None] = ContextVar("forge_dashboard", default=None)


def enabled() -> bool:
    """Keep automation and redirected streams untouched."""
    return (
        sys.stdout.isatty()
        and sys.stderr.isatty()
        and os.getenv("TERM") != "dumb"
        and not os.getenv("FORGE_TERMINAL_OWNER")
        and not any(
            os.getenv(k, "").lower() in {"true", "1"}
            for k in ("CI", "GITHUB_ACTIONS", "FORGE_STAGE_STREAM")
        )
    )


def tail(path: Path, rows: int) -> list[str]:
    """Read a bounded viewport without truncating the transcript."""
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 65536))
        data = stream.read(65536).decode(errors="replace")
    lines = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", data).splitlines()
    lines = [line for line in lines if line.strip() and not hidden_activity(line)]
    return [sanitize("".join(c for c in line if c.isprintable())) for line in lines[-rows:]]


@contextmanager
def dashboard(title: str, status: Callable[[], RenderableType] | None = None) -> Iterator[Live]:
    """Redirect inherited descriptors, including grandchildren, until terminal restoration."""
    owner = _active.get()
    if owner is not None:
        yield owner
        return
    if os.getenv("FORGE_TERMINAL_OWNER"):
        raise RuntimeError("A parent Forge session already owns this terminal")
    started = time.monotonic()
    with (
        tempfile.NamedTemporaryFile(prefix="forge-", suffix=".log", delete=False) as log,
        os.fdopen(os.dup(1), "w") as output,
        os.fdopen(os.dup(2), "w") as error,
    ):
        path = Path(log.name)
        console = Console(file=output, force_terminal=True)

        report = LiveReport(
            plain=True,
            passive=True,
            title=title,
            provisioning=title.rsplit(" | ", 1)[-1].lower()
            in {"setup", "setup-tools", "provision"},
        )
        offset = 0
        discarding = False

        def frame() -> RenderableType:
            nonlocal offset, discarding
            width, height = os.get_terminal_size(output.fileno())
            console.width, console.height = width, height
            with path.open("rb") as stream:
                stream.seek(offset)
                # Bound work per refresh so heavy child output cannot
                # monopolize the terminal renderer.
                budget = 256 * 1024
                while budget >= 64 * 1024:
                    line = stream.readline(64 * 1024)
                    if not line:
                        break
                    complete = line.endswith(b"\n")
                    if discarding:
                        offset += len(line)
                        budget -= len(line)
                        discarding = not complete
                        continue
                    if not complete:
                        if len(line) == 64 * 1024:
                            offset += len(line)
                            budget -= len(line)
                            discarding = True
                        break
                    offset += len(line)
                    budget -= len(line)
                    if line.startswith(b"FORGE_PLAN "):
                        try:
                            names = json.loads(line[11:])
                        except (UnicodeError, ValueError):
                            continue
                        if isinstance(names, list) and all(isinstance(item, str) for item in names):
                            report.plan([sanitize(item) for item in names])
                        continue
                    if line.startswith(b"FORGE_STAGE "):
                        try:
                            name, state, elapsed = json.loads(line[12:])
                        except (UnicodeError, ValueError, TypeError):
                            continue
                        if (
                            isinstance(name, str)
                            and isinstance(state, str)
                            and isinstance(elapsed, (int, float))
                        ):
                            report.stage(
                                StageEvent(
                                    sanitize(name),
                                    sanitize(state),
                                    float(elapsed),
                                )
                            )
                        continue
                    if line.startswith((b"Forge live ", b"Forge peaks ")):
                        report.performance(line.decode(errors="replace").strip())
                        continue
                    report.capture_activity(line)
            summary: RenderableType = report.dashboard()
            if status is None:
                return summary
            release = status()
            if width >= 104 and width >= height * 2:
                grid = Table.grid(expand=True)
                grid.add_column(ratio=1)
                grid.add_column(ratio=1)
                grid.add_row(release, summary)
                return grid
            return Group(release, summary)

        sys.stdout.flush()
        sys.stderr.flush()

        def terminate(signum: int, _frame: object) -> None:
            raise SystemExit(128 + signum)

        previous = signal.getsignal(signal.SIGTERM)
        handle = (
            threading.current_thread() is threading.main_thread() and previous == signal.SIG_DFL
        )
        stdout_inherit = os.get_inheritable(1)
        stderr_inherit = os.get_inheritable(2)
        previous_owner = os.environ.get("FORGE_TERMINAL_OWNER")
        try:
            os.environ["FORGE_TERMINAL_OWNER"] = str(os.getpid())
            if handle:
                signal.signal(signal.SIGTERM, terminate)
            os.dup2(log.fileno(), 1)
            os.dup2(log.fileno(), 2)
            live = Live(
                get_renderable=frame,
                console=console,
                screen=True,
                redirect_stdout=False,
                redirect_stderr=False,
                refresh_per_second=4,
            )
            report.live = live
            token = _active.set(live)
            stream_token = terminal_stream.set(True)
            try:
                # Rich's context manager cannot exit if its own start is interrupted.
                live.start(refresh=True)
                if status is None and report.provision is None:
                    report.enable_keys()
                yield live
            finally:
                try:
                    with suppress(Exception):
                        live.stop()
                finally:
                    try:
                        report.restore_keys()
                    finally:
                        report.live = None
                        terminal_stream.reset(stream_token)
                        _active.reset(token)
        finally:
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            finally:
                os.dup2(output.fileno(), 1, inheritable=stdout_inherit)
                os.dup2(error.fileno(), 2, inheritable=stderr_inherit)
                if handle:
                    signal.signal(signal.SIGTERM, signal.SIG_DFL)
                if previous_owner is None:
                    os.environ.pop("FORGE_TERMINAL_OWNER", None)
                else:
                    os.environ["FORGE_TERMINAL_OWNER"] = previous_owner
            console.print(Text("\n".join(tail(path, 8))))
            console.print(Text(f"{title} | {time.monotonic() - started:.1f}s | Log {path}"))
