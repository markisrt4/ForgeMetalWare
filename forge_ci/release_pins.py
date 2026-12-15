"""Verify enrolled consumer pin layouts before release authorization."""

import base64
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

INSTALLER = ("scripts/install_forge_ci.sh", r"(?<=version=)\d+\.\d+\.\d+")
APPLICATION = [
    INSTALLER,
    ("ci/quality_gate.py", r'(?<=installed != ")\d+\.\d+\.\d+'),
    (
        "ci/unit_test/test_quality_gate.py",
        r'(?<=commands = \[\]\n    monkeypatch.setattr\(quality_gate, "version", lambda name: ")\d+\.\d+\.\d+',
    ),
]


def verify_pins(
    owner: str,
    targets: list[tuple[str, str, str]],
    version: str,
    read: Callable[[str], Any],
) -> dict[str, str]:
    """Reject inconsistent, missing or newer pins at immutable consumer revisions."""
    revisions = {}
    for name, branch, layout in targets:
        prefix = f"repos/{owner}/{name}"
        sha = read(f"{prefix}/commits/{quote(branch, safe='')}")["sha"]
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise ValueError("Invalid consumer revision")
        pins = set()
        for path, pattern in APPLICATION if layout == "application" else [INSTALLER]:
            entry = read(f"{prefix}/contents/{path}?ref={sha}")
            if entry["type"] != "file" or entry["encoding"] != "base64":
                raise ValueError("Unsupported pin file")
            matches = re.findall(pattern, base64.b64decode(entry["content"]).decode())
            if len(matches) != 1:
                raise ValueError(f"Invalid release pin count in {name}")
            pins.add(matches[0])
        if len(pins) != 1 or tuple(map(int, pins.pop().split("."))) > tuple(
            map(int, version.split("."))
        ):
            raise ValueError(f"Inconsistent or newer pins in {name}")
        revisions[name] = sha
    return revisions
