"""Filter routine pytest progress without touching diagnostic bodies."""

import json
import math
import re

from forge_core.diagnostics import routine_build, routine_progress


def compact_performance(line: str) -> str:
    """Render sampled performance without dumping internal JSON."""
    prefix = "Forge peaks "
    if not line.startswith(prefix):
        return line
    try:
        report = json.loads(line[len(prefix) :])
    except (ValueError, TypeError):
        return line
    if not isinstance(report, dict) or report.get("schema_version") != 1:
        return line

    count = report.get("count")
    if type(count) is not int or count <= 0:
        return line

    fields = [f"{count} samples"]
    peaks = report.get("peaks")
    if isinstance(peaks, dict):
        for key, label, scale, unit in (
            ("minimum_available_bytes", "RAM available min", 1024**2, " MiB"),
            ("tree_summed_rss_bytes", "Tree RSS peak", 1024**2, " MiB"),
            ("process_rss_bytes", "Process RSS peak", 1024**2, " MiB"),
            ("temperature_celsius", "Temperature peak", 1, " C"),
        ):
            value = peaks.get(key)
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            ):
                fields.append(f"{label} {value / scale:.1f}{unit}")

    for key, label in (
        ("host_cpu", "Host CPU"),
        ("tree_cpu", "Tree CPU"),
        ("process_cpu", "Process CPU"),
    ):
        metric = report.get(key)
        if not isinstance(metric, dict):
            continue
        for name, description in (
            ("average_percent", "avg"),
            ("peak_percent", "peak"),
        ):
            value = metric.get(name)
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            ):
                fields.append(f"{label} {description} {value:.1f}%")

    partial = report.get("partial_tree_intervals")
    if type(partial) is int and partial > 0:
        fields.append(f"{partial} partial tree intervals")

    provenance = report.get("provenance")
    if isinstance(provenance, dict):
        fields.append("provenance=" + json.dumps(provenance, separators=(",", ":"), sort_keys=True))

    return "Forge command performance: " + ", ".join(fields)


def aggregate_line(line: bytes) -> bool:
    """Keep counts and performance even when the successful stage body is omitted."""
    return line.startswith((b"Forge pytest ", b"Forge peaks ", b"Forge performance: ")) or bool(
        re.match(rb"^(?:=+\s*)?\d+ (?:passed|failed|skipped|errors?)\b.* in [\d.]+s", line)
    )


def compact_pytest(section: bytes) -> bytes:
    """Remove routine progress while preserving diagnostic bodies."""
    text = section.decode("utf-8", errors="replace")
    text = re.sub(r"\x1eFORGE_TEST [^\r\n]*(?:\r?\n|$)", "", text)
    lines = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text).splitlines()
    progress = re.compile(
        r"^(?:\S+\.py\s+)?[.sSxX]+\s+\[\s*\d+%\]$"
        r"|^\[gw\d+\]\s+\[\s*\d+%\]\s+(?:PASSED|SKIPPED|XFAIL|SUBPASSED)\b"
        r"|^\S+\.py::.*\s+(?:PASSED|SKIPPED|XFAIL)\s+\[\s*\d+%\]\s*$"
    )
    kept: list[str] = []
    diagnostics = False
    for line in lines:
        clean = line.strip()
        if clean.startswith(("FORGE_TEST ", "Forge live {")):
            continue
        if clean.startswith("FORGE_"):
            raw = clean.encode()
            if plan_record(raw) is not None or stage_record(raw) is not None:
                continue
        if re.match(r"^=+ (?:FAILURES|ERRORS|WARNINGS|short test summary)", line):
            diagnostics = True
        elif re.match(r"^=+ test session starts|^--- Forge stage: |^\+ ", line) or re.match(
            r"^(?:=+\s*)?\d+ (?:passed|failed|skipped|errors?)\b.* in [\d.]+s", line
        ):
            diagnostics = False
        if not diagnostics and (
            progress.search(clean) or routine_progress(line) or routine_build(line)
        ):
            continue
        kept.append(compact_performance(line))
    if kept == lines and b"\x1eFORGE_TEST " not in section:
        return section
    return ("\n".join(kept) + "\n").encode() if kept else b""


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
            (pending if active and not aggregate_line(line) else outside).extend(line)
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


def summarize_builds(lines: list[str]) -> list[str]:
    """Collapse only completed successful local package-build stages."""
    result: list[str] = []
    pending: list[str] = []
    for line in lines:
        if line.startswith("+ ") and line.endswith(" -m build"):
            result.extend(pending)
            pending = [line]
        elif pending:
            pending.append(line)
            if line.startswith("Stage completed:"):
                if line.startswith("Stage completed: exit 0 ") and any(
                    item.startswith("Successfully built ") for item in pending
                ):
                    result.append(pending[0])
                    result.extend(
                        item
                        for item in pending[1:-1]
                        if item.startswith("Successfully built ")
                        or re.search(r"warning|error", item, re.IGNORECASE)
                    )
                    result.append(line)
                else:
                    result.extend(pending)
                pending = []
        else:
            result.append(line)
    result.extend(pending)
    return result


def summarize(data: bytes) -> bytes:
    """Condense complete successful pytest runs; preserve all uncertain diagnostics."""
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    value = re.sub(r"\x1eFORGE_TEST [^\r\n]*(?:\r?\n|$)", "", value)
    lines = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value).splitlines()
    lines = [line for line in lines if not line.startswith("FORGE_TEST ")]
    outcome = re.compile(
        r"^(?:=+\s*)?\d+ (?:passed|failed|skipped|error[s]?|xfailed|xpassed|deselected)"
        r".*\bin \d+(?:\.\d+)?s(?: \(\d+:\d+:\d+\))?(?:\s*=+)?$"
    )
    # Only remove known pytest boilerplate from complete runs. Unknown lines
    # (including tracebacks, setup failures and other tools) remain intact.
    progress = re.compile(r"^\S+\.py\s+[.sSxX]+\s+\[\s*\d+%\]$")
    verbose_progress = re.compile(r"^\S+\.py::\S+\s+(?:PASSED|SKIPPED|XFAIL)\s+\[\s*\d+%\]$")
    result: list[str] = []
    pending: list[str] = []
    for line in lines:
        if re.fullmatch(r"=+ test session starts =+", line):
            result.extend(pending)
            pending = [line]
        elif pending:
            pending.append(line)
            if outcome.fullmatch(line):
                boundary = next(
                    (
                        index
                        for index, item in enumerate(pending)
                        if re.match(
                            r"^=+ (?:FAILURES|ERRORS|WARNINGS|short test summary)",
                            item,
                        )
                    ),
                    len(pending),
                )
                result.extend(
                    item
                    for item in pending[:boundary]
                    if not (
                        progress.fullmatch(item)
                        or verbose_progress.fullmatch(item)
                        or re.fullmatch(r"=+ test session starts =+", item)
                        or item.startswith(
                            (
                                "platform ",
                                "rootdir: ",
                                "configfile: ",
                                "testpaths: ",
                                "plugins: ",
                                "collected ",
                            )
                        )
                    )
                )
                result.extend(pending[boundary:])
                pending = []
        else:
            result.append(line)
    result.extend(pending)
    result = summarize_builds(result)
    result = [compact_performance(line) for line in result]
    if not any(outcome.fullmatch(line) for line in lines):
        if result == lines and b"FORGE_TEST " not in data:
            return data
        return ("\n".join(result) + "\n").encode("utf-8")
    # Do not apply global progress filters to diagnostic bodies.
    if any(
        re.match(r"^=+ (?:FAILURES|ERRORS|WARNINGS|short test summary)", line) for line in lines
    ):
        return ("\n".join(result) + "\n").encode("utf-8")
    # Preserve unknown output, but discard successful hosted job step chatter.
    result = [
        line
        for line in result
        if not re.fullmatch(r"[.sSxX]+\s+\[\s*\d+%\]", line)
        and not re.fullmatch(r"\s+✓ (?:Run |Post Run |Set up job$|Complete job$).*", line)
    ]
    return ("\n".join(result) + "\n").encode("utf-8")
