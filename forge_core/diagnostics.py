"""Extract one bounded diagnostic per tool finding from stage logs."""

import re

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_RUFF = re.compile(r"^[A-Z]+[0-9]{2,4}\b|^invalid-syntax:")
_LOCATION = re.compile(
    r"^.+?:\d+(?::\d+)?:\s+(?:fatal error:|error:|warning:|[A-Z]+\d+\b)"
)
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
