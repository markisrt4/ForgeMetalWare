"""Fingerprint the installed validation environment."""

import hashlib
import json
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from forge_core.toolchain import tool_versions


def fingerprint(root: Path, *, tools: dict[str, str] | None = None, portable: bool = False) -> str:
    """Hash installed distributions and repository configuration."""
    packages = sorted(
        (
            dist.metadata["Name"].lower(),
            dist.version,
            hashlib.sha256((dist.read_text("RECORD") or "").encode()).hexdigest(),
            hashlib.sha256((dist.read_text("direct_url.json") or "").encode()).hexdigest(),
        )
        for dist in metadata.distributions()
        if dist.metadata["Name"]
    )
    configuration = {}
    names = ["pyproject.toml", "forge-ci.toml"]
    policy = root / "forge-ci.toml"
    if policy.is_file():
        with policy.open("rb") as stream:
            constraints = tomllib.load(stream).get("environment", {}).get("constraints")
        if isinstance(constraints, str):
            target = (root / constraints).resolve()
            if target.is_relative_to(root.resolve()) and target.is_file():
                names.append(constraints)
    for name in names:
        path = root / name
        if path.is_file():
            configuration[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    payload = {
        "python": sys.version,
        "prefix": "" if portable else sys.prefix,
        "packages": packages,
        "tools": tool_versions() if tools is None else tools,
        "configuration": configuration,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
