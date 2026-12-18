"""Compatibility entry point for forge_core.clipboard."""

import sys

from forge_core import clipboard as _implementation
from forge_core.clipboard import (
    bounded_report,
    clipboard_command,
    copy,
    copy_native,
    listen,
    main,
    probe_relay,
    quality_report,
    redirected_file,
    relay,
    remove_owned_socket,
    sanitize_report,
    stop_listener,
    summarize,
    summarize_builds,
    verify_termux,
)

if __name__ == "__main__":
    raise SystemExit(main())
sys.modules[__name__] = _implementation

__all__ = [
    "bounded_report",
    "clipboard_command",
    "copy",
    "copy_native",
    "listen",
    "main",
    "probe_relay",
    "quality_report",
    "redirected_file",
    "relay",
    "remove_owned_socket",
    "sanitize_report",
    "stop_listener",
    "summarize",
    "summarize_builds",
    "verify_termux",
]
