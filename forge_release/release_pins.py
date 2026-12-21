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
        if layout == "contract":
            import tomllib

            from forge_core.ecosystem import compatible, requirements

            entry = read(f"{prefix}/contents/forge.toml?ref={sha}")
            if entry["type"] != "file" or entry["encoding"] != "base64":
                raise ValueError("Unsupported consumer contract")
            limits = requirements(
                tomllib.loads(base64.b64decode(entry["content"]).decode())["platform"]
            )
            if not compatible(version, limits):
                raise ValueError(f"Incompatible platform requirements in {name}")
            revisions[name] = sha
            continue
        pins = set()
        for path, pattern in APPLICATION if layout == "application" else [INSTALLER]:
            entry = read(f"{prefix}/contents/{path}?ref={sha}")
            if entry["type"] != "file" or entry["encoding"] != "base64":
                raise ValueError("Unsupported pin file")
            source = base64.b64decode(entry["content"]).decode()
            if path == INSTALLER[0] and "ci/forge.lock" in source:
                import tomllib

                lock = read(f"{prefix}/contents/ci/forge.lock?ref={sha}")
                if lock["type"] != "file" or lock["encoding"] != "base64":
                    raise ValueError("Unsupported consumer lock")
                pin = tomllib.loads(base64.b64decode(lock["content"]).decode())
                if not re.fullmatch("[a-f0-9]{64}", pin["manifest"]):
                    raise ValueError("Invalid consumer manifest digest")
                source = "version=" + pin["version"]
                if not re.fullmatch(r"version=\d+\.\d+\.\d+", source):
                    raise ValueError("Invalid consumer version")
            matches = re.findall(pattern, source)
            if len(matches) != 1:
                raise ValueError(f"Invalid release pin count in {name}")
            pins.add(matches[0])
        if len(pins) != 1 or tuple(map(int, pins.pop().split("."))) > tuple(
            map(int, version.split("."))
        ):
            raise ValueError(f"Inconsistent or newer pins in {name}")
        revisions[name] = sha
    return revisions
