"""Extract one bounded diagnostic per tool finding from stage logs."""

import re
import sys

from forge_core.lifecycle import Outcome, describe_exit
from forge_core.redaction import sanitize

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_RUFF = re.compile(r"^[A-Z]+[0-9]{2,4}\b|^invalid-syntax:")
_LOCATION = re.compile(r"^.+?:\d+(?::\d+)?:\s+(?:fatal error:|error:|warning:|[A-Z]+\d+\b)")
_TEST = re.compile(r"^(?:FAILED|ERROR)\s+\S+")
_FOOTER = re.compile(
    r"^(?:Found \d+ errors?|Stage completed:|\d+ errors? fixed|No fixes available|\d+ unsafe fix)"
)


def findings(stage: str, text: str) -> list[str]:
    """Group contextual lines and preserve unrecognized failures as a single block."""
    lines = [
        line.rstrip()
        for line in _ANSI.sub("", text).splitlines()
        if line.strip()
        and not passed_test(line)
        and not line.startswith("+ ")
        and not _FOOTER.match(line)
    ]
    if stage.lower() == "pytest":
        failures = [line for line in lines if _TEST.match(line)]
        if failures:
            assertions = [
                line for line in lines if re.match(r"^E\s+(?:assert\b|AssertionError\b)", line)
            ]
            return list(dict.fromkeys([*failures, *assertions]))
    starts = [
        i
        for i, line in enumerate(lines)
        if _LOCATION.match(line) or (stage.startswith("Ruff") and _RUFF.match(line))
    ]
    if not starts:
        starts = [0]
    blocks = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(lines)
        body = "\n".join(lines[start:end]).strip()
        if body:
            blocks.append(body[:4096])
    return list(dict.fromkeys(blocks))


_OUTCOME = re.compile(r"^(?:Diagnostic log|Overall result|Exit code|Outcome|Result|Lifecycle):")
_METADATA = re.compile(
    r"^(?:Repository|Branch|Commit|Revision|Diagnostic log|Overall result|Exit code|Outcome|Environment|Profile|Candidate|Release status|Stage):"
    r"|^Failed stage:|^Active diagnostics \||^\[.+ / .+ / .+\]$"
)
_FAILURE = re.compile(
    r"\b(?:fail(?:ed|ure)?|error|fatal|traceback|exception|panic|\w+Error|\w+Exception)\b"
    r"|^E\s+|^\s*File \"|^\s*>\s+",
    re.IGNORECASE,
)


_COMMAND = re.compile(rb"(?m)^\+ [^\r\n]{160,}")
_STAGE = re.compile(
    rb"(?m)^(?:--- Forge stage: [^\r\n]* ---|\[(?:python|native) / [^\r\n]+ / [0-9a-f]{8}\])\n"
)
_DETAIL = re.compile(
    r"^\s*(?:Would reformat:|Would format:|FAILED |ERROR |E\s+(?:assert\b|\w*Error\b)|AssertionError\b)"
    r"|\] (?:FAILED|ERROR) \S+|\.py::.* (?:FAILED|ERROR) \[|^Traceback \(|^\w+(?:Error|Exception):"
    r"|: \d+ lines \(limit \d+\)"
)


def command_summary(heading: str) -> str:
    """Show the invocation kind without copying an unbounded target list."""
    if len(heading.encode()) < 162:
        return heading
    words = heading.split(maxsplit=6)
    if words[:1] == ["+"]:
        words = words[1:]
    tool = words[0] if words else ""
    name = tool.rsplit("/", 1)[-1]
    if name == "ruff" and words[1:2] in (["check"], ["format"]):
        tool += " " + words[1]
    elif name.startswith("python") and "-m" in words[:4]:
        module = words[words.index("-m") + 1 :][:1]
        if module:
            tool += " -m " + module[0]
    if not tool.startswith("/") and not re.fullmatch(r"[\w. -]{1,64}", tool):
        tool = "command"
    return f"+ {tool} [arguments omitted, {len(heading.encode())} bytes]"


def compact_commands(data: bytes) -> bytes:
    """Compact only displayed command headings, leaving the log untouched."""
    data = _COMMAND.sub(
        lambda match: command_summary(match[0].decode(errors="replace")).encode(), data
    )
    return re.sub(rb"\n(?:[ \t\r]*\n){2,}", b"\n\n", data)


def fit_report(data: bytes, limit: int) -> bytes:
    """Share the available bytes across stages, redistributing unused space."""
    data = compact_commands(data)
    if len(data) <= limit:
        return data
    starts = [match.start() for match in _STAGE.finditer(data)]
    if not starts:
        return _fit_lines(data, limit)
    header = _fit_lines(data[: starts[0]], limit // 4)
    sections = [
        data[start:end] for start, end in zip(starts, [*starts[1:], len(data)], strict=True)
    ]
    remaining = limit - len(header)
    output = [b""] * len(sections)
    for count, index in enumerate(sorted(range(len(sections)), key=lambda i: len(sections[i]))):
        share = remaining // (len(sections) - count)
        output[index] = _fit_lines(sections[index], share)
        remaining -= len(output[index])
    return header + b"".join(output)


def _fit_lines(data: bytes, limit: int) -> bytes:
    """Select complete diagnostic lines in source order without changing the log."""
    if len(data) <= limit:
        return data

    lines = data.splitlines(keepends=True)
    priorities = [3] * len(lines)
    for index, raw in enumerate(lines):
        line = _ANSI.sub("", raw.decode(errors="replace")).rstrip()
        if _OUTCOME.match(line) or line.startswith(("FAIL  ", "Failed stage:")):
            priorities[index] = -1
        elif (
            passed_test(line)
            or re.fullmatch(r"\s*\S+\.py::\S+.*", line)
            and not re.search(r"\s(?:FAILED|ERROR)\b", line)
            or routine_build(line)
            or line.startswith(("+ ", "Stage completed:", "FORGE_TEST ", "\x1eFORGE_TEST "))
        ):
            priorities[index] = 4
        elif line.startswith('{"metrics":'):
            priorities[index] = 3
        elif (
            line.startswith(
                (
                    "Forge pytest ",
                    "Forge peaks ",
                    "Forge performance: ",
                    "Forge command performance: ",
                )
            )
            or re.search(r"\d+ (?:passed|failed|skipped|errors?)\b.* in [\d.]+s", line)
            or _METADATA.match(line)
            or _DETAIL.search(line)
            or _STAGE.match(raw)
        ):
            priorities[index] = 0
        elif _FAILURE.search(line) or _LOCATION.match(line) or _RUFF.match(line):
            priorities[index] = 1
            for nearby in range(max(0, index - 2), min(len(lines), index + 4)):
                if priorities[nearby] == 3:
                    priorities[nearby] = 2

    # Reserve the longest possible marker before allocating any content.
    def marker(count: int, size: int) -> bytes:
        return f"\n[Report truncated: {count} lines omitted, {size} bytes omitted]\n".encode()

    remaining = limit - len(marker(len(lines), len(data)))
    if remaining < 0:
        return marker(len(lines), len(data))[: max(0, limit)]
    selected: dict[int, bytes] = {}
    partial = False
    retained_bytes = 0
    for index in sorted(range(len(lines)), key=priorities.__getitem__):
        if len(lines[index]) <= remaining:
            selected[index] = lines[index]
            remaining -= len(lines[index])
            retained_bytes += len(lines[index])
        elif priorities[index] <= 1 and not partial and remaining >= 128:
            excerpt = lines[index][: remaining // 2].decode(errors="ignore").encode()
            selected[index] = excerpt + "…\n".encode()
            remaining -= len(selected[index])
            partial = True
            retained_bytes += len(excerpt)
    body = b"".join(selected[index] for index in sorted(selected))
    if not body:
        # Even a single oversized line can carry useful diagnostic text.
        first = priorities.index(min(priorities))
        body = lines[first][:remaining].decode(errors="ignore").encode()
        retained_bytes = len(body)
    omitted = len(lines) - len(selected) + int(partial)
    omitted_bytes = len(data) - retained_bytes
    return body + marker(omitted, omitted_bytes)


_SCHEDULE = re.compile(
    r"(?:\[gw\d+\]\s+)?(?:\[\s*\d+%\]\s+)?"
    r"(?:[^\s:]+\.py::[^\s\[]+(?:\[.*\])?"
    r"|scheduling tests via \w+Scheduling"
    r"|(?:created|initialized|ready):\s+\d+/\d+ workers"
    r"|(?:gw\d+ [CI]+\s*)+)"
)


def routine_progress(line: str) -> bool:
    """Identify standalone scheduling rows and internal streams, never worker errors."""
    clean = _ANSI.sub("", line).strip()
    if clean.startswith(("FORGE_TEST ", "Forge live {")):
        return True
    if _TEST.match(clean) or re.search(r"\s(?:FAILED|ERROR|XPASS|RERUN)\b", clean):
        return False
    return bool(_SCHEDULE.fullmatch(clean) or passed_test(clean))


def hidden_activity(line: str) -> bool:
    """Keep wire records out of both Rich renderers."""
    return routine_progress(line) or line.lstrip().startswith(
        ("FORGE_STAGE ", "FORGE_PLAN ", "Forge peaks {", "Forge pytest {")
    )


def passed_test(line: str) -> bool:
    """Recognize serial and worker outcomes before inspecting parameter text."""
    if _TEST.match(line) or line.startswith(("E ", "AssertionError:", "Traceback ")):
        return False
    return bool(
        re.search(
            r"\b(?:PASSED|SUBPASSED|XFAIL)\s+\[\s*\d+%\]\s*$"
            r"|\.py::.*\s+(?:PASSED|XFAIL)\s*$"
            r"|\[gw\d+\]\s+(?:\[\s*\d+%\]\s+)?(?:PASSED|SUBPASSED|XFAIL)\b",
            line,
        )
    )


def failed_diagnostics(raw: str) -> list[str]:
    """Rank causal hosted diagnostics ahead of runner annotations and chatter."""
    primary: list[str] = []
    context: list[str] = []
    fallback: list[str] = []
    for source in sanitize(raw).splitlines():
        original = re.sub(r"^\d{4}-\d\d-\d\dT\S+[ \t]", "", _ANSI.sub("", source)).rstrip()
        line = original.strip()
        if (
            not line
            or line.startswith(("[command]", "##[group]", "##[endgroup]", "+ "))
            or routine_progress(line)
            or re.search(r'\becho\s+["\x27].*::error::', line)
            or routine_build(line)
        ):
            continue
        if (
            _DETAIL.search(line)
            or _LOCATION.match(line)
            or _RUFF.match(line)
            or "Native integration tests skipped" in line
            or ("test_native_" in line and " SKIPPED " in line)
            or re.search(r"\b(?:\w*Error|Exception):|Lifecycle: superseded|^Failed stage:", line)
        ):
            primary.append(original)
        elif re.search(r'(?i)error:|warning:|##\[error\]|::error|traceback|^File "|^E\s+', line):
            context.append(original)
        else:
            fallback.append(original)
    if not primary and all("Process completed with exit code" in item for item in context):
        primary.extend(fallback[-40:])
    ranked = list(dict.fromkeys(primary + context))
    if len(ranked) > 200:
        return [*ranked[:199], "[Report truncated: further diagnostics omitted]"]
    return ranked or ["No failed-step log content available"]


def routine_build(line: str) -> bool:
    """Recognize packaging and native build progress, preserving warnings."""
    return bool(
        re.match(
            r"^(?:copying .+ -> |creating (?:build|dist)/|running (?:build|install|egg_info)\b"
            r"|building package$|adding '.+'|\[\s*\d+%\] (?:Building|Linking|Built target))",
            line,
        )
    ) and not re.search(r"error:|warning:|failed", line, re.IGNORECASE)


def outcome_detail(result: Outcome) -> str:
    """Render plain diagnostics separately from machine output."""
    return f"Reason: {result.reason}\nRecommended action: {result.action}"


def report_exit(status: int, source: str) -> int:
    """Keep structured stdout and redirected diagnostics byte compatible."""
    if status and sys.stderr.isatty():
        print(outcome_detail(describe_exit(status, [], source=source)), file=sys.stderr)
    return status
