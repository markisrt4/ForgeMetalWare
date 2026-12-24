"""Filter routine pytest progress without touching diagnostic bodies."""

import re


def compact_pytest(section: bytes) -> bytes:
    """Remove known successful progress only within a pytest stage."""
    lines = section.decode("utf-8", errors="replace").splitlines()
    boundary = next(
        (
            i
            for i, line in enumerate(lines)
            if re.match(r"^=+ (?:FAILURES|ERRORS|WARNINGS|short test summary)", line)
        ),
        len(lines),
    )
    if not any(re.search(r"(?:^| )-m pytest(?: |$)", line) for line in lines[:boundary]):
        return section
    progress = re.compile(
        r"^(?:\S+\.py\s+)?[.sSxX]+\s+\[\s*\d+%\]$"
        r"|^\[gw\d+\]\s+\[\s*\d+%\]\s+(?:PASSED|SKIPPED|XFAIL|SUBPASSED)\b"
        r"|^\S+\.py::.*\s+(?:PASSED|SKIPPED|XFAIL)\s+\[\s*\d+%\]\s*$"
    )
    kept = [line for i, line in enumerate(lines) if i >= boundary or not progress.search(line)]
    return ("\n".join(kept) + "\n").encode()
