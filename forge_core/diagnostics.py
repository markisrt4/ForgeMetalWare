"""Extract one bounded diagnostic per tool finding from stage logs."""

import re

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
        if line.strip() and not line.startswith("+ ") and not _FOOTER.match(line)
    ]
    if stage.lower() == "pytest":
        failures = [line for line in lines if _TEST.match(line)]
        if failures:
            return list(dict.fromkeys(failures))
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


_METADATA = re.compile(
    r"^(?:Repository|Branch|Commit|Revision|Diagnostic log|Overall result|Exit code|Outcome):"
    r"|^Active diagnostics \||^\[.+ / .+ / .+\]$"
)
_FAILURE = re.compile(
    r"\b(?:fail(?:ed|ure)?|error|fatal|traceback|exception|panic|\w+Error|\w+Exception)\b"
    r"|^E\s+|^\s*File \"|^\s*>\s+",
    re.IGNORECASE,
)


def fit_report(data: bytes, limit: int) -> bytes:
    """Select complete diagnostic lines in source order without changing the log."""
    if len(data) <= limit:
        return data

    lines = data.splitlines(keepends=True)
    priorities = [3] * len(lines)
    for index, raw in enumerate(lines):
        line = _ANSI.sub("", raw.decode(errors="replace")).rstrip()
        if _METADATA.match(line):
            priorities[index] = 0
        elif _FAILURE.search(line) or _LOCATION.match(line) or _RUFF.match(line):
            priorities[index] = 1
            for nearby in range(max(0, index - 2), min(len(lines), index + 4)):
                priorities[nearby] = min(priorities[nearby], 2)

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
        elif priorities[index] == 1 and not partial and remaining >= 128:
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
