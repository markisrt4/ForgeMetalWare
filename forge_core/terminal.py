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
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from forge_core import theme
from forge_core.diagnostics import hidden_activity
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

        phases: dict[str, str] = {}
        offset = 0

        def frame() -> RenderableType:
            nonlocal offset
            width, height = os.get_terminal_size(output.fileno())
            console.width, console.height = width, height
            with path.open("rb") as stream:
                stream.seek(offset)
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    offset += len(line)
                    if line.startswith(b"FORGE_PLAN "):
                        try:
                            names = json.loads(line[11:])
                        except (UnicodeError, ValueError):
                            continue
                        if isinstance(names, list):
                            for item in names:
                                if isinstance(item, str):
                                    phases[sanitize(item)] = "WAIT"
                    if line.startswith(b"FORGE_STAGE "):
                        try:
                            name, state, _ = json.loads(line[12:])
                        except (UnicodeError, ValueError, TypeError):
                            continue
                        if isinstance(name, str) and isinstance(state, str):
                            phases[sanitize(name)] = sanitize(state)
            done = theme.completed_count(phases.values())
            progress = theme.progress_label(done, len(phases)) if phases else "Starting"
            ordered = sorted(phases.items(), key=lambda item: item[1] not in {"RUN", "FAIL"})
            visible = ordered[: max(1, height // 2 - 3)]
            stages = "\n".join(f"{state}  {name}" for name, state in visible)
            wide = width >= 104 and width >= height * 2
            rows = max(1, height - 6 if wide else height // 3)
            lines = tail(path, rows)
            detail = Panel(
                Text("\n".join(lines), no_wrap=True, overflow="ellipsis"),
                title="Activity",
                border_style="cyan",
            )
            if status:
                summary = status()
            else:
                elapsed = time.monotonic() - started
                summary = Panel(
                    Text(f"RUN  {title} | {progress}\n{stages}\nElapsed {elapsed:.0f}s\n{path}"),
                    title="Forge CI",
                    border_style="blue",
                )
            if status and phases:
                detail = Panel(Group(Text(f"Local stages {progress}"), detail))
            if wide:
                grid = Table.grid(expand=True)
                grid.add_column(ratio=1)
                grid.add_column(ratio=1)
                grid.add_row(summary, detail)
                return grid
            return Group(detail, summary)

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
            token = _active.set(live)
            try:
                # Rich's context manager cannot exit if its own start is interrupted.
                live.start(refresh=True)
                yield live
            finally:
                _active.reset(token)
                with suppress(Exception):
                    live.stop()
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
