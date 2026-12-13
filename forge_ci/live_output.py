"""Keep the active test on one terminal line and preserve normal diagnostics."""

from __future__ import annotations

import json
import re
import shutil
import sys
import time
from typing import IO

EVENT = "\x1eFORGE_TEST "

_TEST_RESULT = re.compile(
    rb"^(?:.*::.*?)?\s*(?:PASSED|FAILED|SKIPPED|XFAIL|XPASS|ERROR)(?:\s|$)"
)


_TEST_NODE = re.compile(rb"^.+\.py::.+ \r?\n$")


def display_test_output(stream: IO[bytes], log: IO[bytes]) -> None:
    """Render test-start events and forward ordinary output without ANSI in the log."""
    active = False
    started = time.monotonic()
    terminal = sys.stdout.buffer
    try:
        for line in stream:
            if line.startswith(EVENT.encode()):
                completed, total, failed, nodeid = json.loads(line[len(EVENT) :])
                elapsed = int(time.monotonic() - started)
                prefix = f"pytest {completed}/{total} | {failed} failed | {elapsed}s | "
                name = nodeid.encode("ascii", "backslashreplace").decode()
                name = "".join(char if char.isprintable() else "?" for char in name)
                width = shutil.get_terminal_size().columns
                available = max(0, width - len(prefix) - 1)
                short_name = name[-available:] if available else ""
                terminal.write(
                    ("\r\x1b[2K" + (prefix + short_name)[: width - 1]).encode()
                )
                terminal.flush()
                active = True
                continue
            log.write(line)
            log.flush()
            if active and (
                not line.strip() or _TEST_RESULT.match(line) or _TEST_NODE.match(line)
            ):
                continue
            if active:
                terminal.write(b"\r\x1b[2K")
                active = False
            terminal.write(line)
            terminal.flush()
    finally:
        if active:
            terminal.write(b"\n")
            terminal.flush()
