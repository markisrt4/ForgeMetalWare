"""Collect automatic clipboard reports for one validation invocation."""

import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from forge_ci.clipboard import bounded_report, clipboard_command, sanitize_report

Sender = Callable[[bytes], bool]
_pending: ContextVar[list[tuple[bytes, Sender]] | None] = ContextVar(
    "clipboard_reports", default=None
)


def _deliver(data: bytes, sender: Sender) -> bool:
    """Keep clipboard transport errors independent of validation status."""
    try:
        return sender(bounded_report(sanitize_report(data)))
    except Exception as exc:  # noqa: BLE001 - transport must not change validation status
        print(f"Clipboard unavailable: {type(exc).__name__}", file=sys.stderr)
        return False


def submit(data: bytes, sender: Sender, *, sensitive: bool = False) -> bool:
    """Queue a report or deliver immediately outside a CLI session."""
    if sensitive or os.environ.get("FORGE_CLIPBOARD_MODE") == "off":
        return False
    pending = _pending.get()
    if pending is None:
        return _deliver(data, sender)
    pending.append((data, sender))
    return True


def combined_pending(data: bytes, *, qualification_failed: bool = False) -> bytes:
    """Prefer failed qualification over intermediate candidate diagnostics."""
    pending = _pending.get()
    if not pending:
        return data
    if qualification_failed:
        # The qualification subprocess submits one combined report after correction.
        return pending[-1][0] + b"\n\n" + data
    return b"\n\n".join(dict.fromkeys([data, *(report for report, _ in pending)]))


def replace_pending(data: bytes, sender: Sender) -> bool:
    """Prefer the outer transaction result over temporary candidate reports."""
    pending = _pending.get()
    if pending is not None:
        pending.clear()
    return submit(data, sender)


@contextmanager
def session() -> Iterator[None]:
    """Flush once when the outermost validation invocation finishes."""
    if _pending.get() is not None:
        yield
        return
    pending: list[tuple[bytes, Sender]] = []
    token = _pending.set(pending)
    try:
        yield
    finally:
        _pending.reset(token)
        if pending:
            payload = b"\n\n".join(dict.fromkeys(data for data, _ in pending))
            if _deliver(payload, pending[0][1]):
                if (
                    clipboard_command()
                    or os.environ.get("FORGE_CLIPBOARD_SOCKET")
                    or not os.environ.get("SSH_CONNECTION")
                ):
                    print("Clipboard: report submitted successfully.", flush=True)
            else:
                print("Clipboard unavailable; consult diagnostic logs.", file=sys.stderr)
