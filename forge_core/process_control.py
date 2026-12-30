"""Shared cancellation control for owned subprocess groups."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable
from threading import Event
from typing import Any


def group_alive(pid: int) -> bool:
    """Determine whether an owned POSIX process group still exists."""
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def signal_process(process: subprocess.Popen[Any], sig: int) -> None:
    """Signal an owned process group or its non-POSIX leader."""
    try:
        if os.name == "posix":
            os.killpg(process.pid, sig)
        elif process.poll() is None:
            if sig == signal.SIGINT:
                process.terminate()
            else:
                process.kill()
    except ProcessLookupError:
        pass


def cancel_process(process: subprocess.Popen[Any], *, grace: float = 5.0) -> None:
    """Interrupt a subprocess group and escalate if it survives."""
    try:
        signal_process(process, signal.SIGINT)
        deadline = time.monotonic() + grace

        while time.monotonic() < deadline:
            process.poll()
            alive = group_alive(process.pid) if os.name == "posix" else process.poll() is None
            if not alive:
                break
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        signal_process(process, signal.SIGKILL if os.name == "posix" else signal.SIGTERM)
        process.wait()


def run_owned(
    command: list[str],
    *,
    timeout: float | None = None,
    check: bool = False,
    cancelled: Event | None = None,
    on_cancel: Callable[[], None] | None = None,
    input: str | bytes | None = None,
    telemetry: Callable[[str], None] | None = None,
    start_monitor: Callable[[int, Callable[[str], None]], Callable[[], str]] | None = None,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Run a command with explicit subprocess-group ownership."""
    if input is not None:
        kwargs["stdin"] = subprocess.PIPE

    with subprocess.Popen(
        command,
        start_new_session=os.name == "posix",
        **kwargs,
    ) as process:
        finish_monitor = None
        try:
            if telemetry is not None:
                try:
                    if start_monitor is not None:
                        finish_monitor = start_monitor(process.pid, telemetry)
                    else:
                        from forge_core.monitor import StageMonitor

                        monitor = StageMonitor(process.pid, emit=telemetry)
                        monitor.start()
                        finish_monitor = monitor.finish
                except Exception:  # noqa: BLE001, S110
                    pass  # Optional monitoring must not prevent command execution.
            if cancelled is None:
                stdout, stderr = process.communicate(input=input, timeout=timeout)
            else:
                deadline = None if timeout is None else time.monotonic() + timeout
                while True:
                    if cancelled.is_set():
                        raise KeyboardInterrupt
                    try:
                        stdout, stderr = process.communicate(input=input, timeout=0.1)
                        break
                    except subprocess.TimeoutExpired:
                        input = None
                        if deadline is not None and time.monotonic() >= deadline:
                            raise
        except KeyboardInterrupt:
            try:
                if on_cancel is not None:
                    on_cancel()
            finally:
                cancel_process(process)
            raise
        except BaseException:
            signal_process(process, signal.SIGKILL if os.name == "posix" else signal.SIGTERM)
            process.wait()
            raise
        finally:
            if finish_monitor is not None and telemetry is not None:
                try:
                    if summary := finish_monitor():
                        telemetry(summary)
                except Exception:  # noqa: BLE001, S110
                    pass  # Optional reporting cannot change the command result.

        result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        if check:
            result.check_returncode()
        return result
