"""Filter routine pytest progress without touching diagnostic bodies."""

import json
import re

from forge_core.diagnostics import passed_test, routine_build


def compact_pytest(section: bytes) -> bytes:
    """Remove routine progress while preserving diagnostic bodies."""
    lines = section.decode("utf-8", errors="replace").split("\n")
    lines = [line for line in lines if not line.startswith(("\x1eFORGE_TEST ", "FORGE_TEST "))]
    if lines and not lines[-1]:
        lines.pop()
    boundary = next(
        (
            i
            for i, line in enumerate(lines)
            if re.match(r"^=+ (?:FAILURES|ERRORS|WARNINGS|short test summary)", line)
        ),
        len(lines),
    )
    progress = re.compile(
        r"^(?:\S+\.py\s+)?[.sSxX]+\s+\[\s*\d+%\]$"
        r"|^\[gw\d+\]\s+\[\s*\d+%\]\s+(?:PASSED|SKIPPED|XFAIL|SUBPASSED)\b"
        r"|^\S+\.py::.*\s+(?:PASSED|SKIPPED|XFAIL)\s+\[\s*\d+%\]\s*$"
    )
    kept = [
        line
        for i, line in enumerate(lines)
        if i >= boundary or not (progress.search(line) or passed_test(line) or routine_build(line))
    ]
    if kept == lines and b"FORGE_TEST " not in section:
        return section
    return ("\n".join(kept) + "\n").encode()


def plan_record(line: bytes) -> list[str] | None:
    """Decode a complete stage plan without interpreting malformed output."""
    if line.startswith(b"FORGE_PLAN "):
        try:
            stages = json.loads(line[11:])
            if isinstance(stages, list) and all(isinstance(name, str) for name in stages):
                return stages
        except (ValueError, TypeError):
            pass
    return None


def stage_record(line: bytes) -> tuple[str, str, float] | None:
    """Decode a streamed transition, retaining malformed records as output."""
    if line.startswith(b"FORGE_STAGE "):
        try:
            name, outcome, elapsed = json.loads(line[12:])
            if (
                isinstance(name, str)
                and isinstance(outcome, str)
                and isinstance(elapsed, (int, float))
            ):
                return name, outcome, float(elapsed)
        except (ValueError, TypeError, OverflowError):
            pass
    return None


def qualification_report(data: bytes) -> bytes:
    """Keep unsuccessful stage bodies and the outer qualification diagnostics."""
    outside = bytearray()
    stages = bytearray()
    warnings = bytearray()
    pending = bytearray()
    active = ""
    for line in data.splitlines(keepends=True):
        if plan_record(line) is not None:
            continue
        transition = stage_record(line)
        if transition is None:
            (pending if active else outside).extend(line)
            continue
        name, outcome, _ = transition
        if outcome == "RUN":
            outside.extend(pending)
            pending.clear()
            active = name
        elif name == active:
            if outcome not in {"PASS", "CACHED PASS", "SKIP"}:
                target = warnings if outcome == "WARN" else stages
                target.extend(f"--- Forge stage: {name} ---\n".encode())
                target.extend(compact_pytest(bytes(pending)))
            pending.clear()
            active = ""
    outside.extend(pending)
    header = compact_pytest(bytes(outside))
    if (stages or warnings) and header and not header.endswith(b"\n"):
        header += b"\n"
    return header + bytes(stages or warnings)
