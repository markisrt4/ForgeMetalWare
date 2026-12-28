"""Fingerprint the installed validation environment."""

import hashlib
import json
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from forge_core.toolchain import tool_versions


def fingerprint(
    root: Path,
    *,
    tools: dict[str, str] | None = None,
    portable: bool = False,
    selection: tuple[str, ...] | None = None,
) -> str:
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
    names = [
        "pyproject.toml",
        "forge-ci.toml",
        "setup.cfg",
        "setup.py",
        "uv.lock",
        "poetry.lock",
        "Pipfile.lock",
        "pdm.lock",
        "requirements.txt",
        "constraints.txt",
    ]
    policy = root / "forge-ci.toml"
    if policy.is_file():
        with policy.open("rb") as stream:
            settings = tomllib.load(stream)
        provision = settings.get("consumer", {}).get("provision", {})
        for table in (settings.get("environment", {}), provision):
            if isinstance(table.get("constraints"), str):
                names.append(table["constraints"])
        for key in ("requirements", "termux_requirements"):
            arguments = provision.get(key, [])
            for index, argument in enumerate(arguments):
                if argument in {"-r", "-c", "--requirement", "--constraint"}:
                    names.extend(arguments[index + 1 : index + 2])
                elif argument.startswith(("--requirement=", "--constraint=")):
                    names.append(argument.partition("=")[2])
                elif argument.startswith(("-r", "-c")):
                    names.append(argument[2:])
    seen: set[Path] = set()
    while names:
        path = (root / names.pop()).resolve()
        if path in seen or not path.is_relative_to(root.resolve()) or not path.is_file():
            continue
        seen.add(path)
        content = path.read_bytes()
        configuration[path.relative_to(root.resolve()).as_posix()] = hashlib.sha256(
            content
        ).hexdigest()
        if path.suffix in {".txt", ".in"}:
            for line in content.decode(errors="replace").splitlines():
                parts = line.split("#", 1)[0].strip().replace("=", " ", 1).split()
                if len(parts) == 2 and parts[0] in {"--requirement", "--constraint", "-r", "-c"}:
                    names.append(str(path.parent / parts[1]))
    payload = {
        "selection": selection,
        "python": sys.version,
        "prefix": "" if portable else sys.prefix,
        "packages": packages,
        "tools": tool_versions() if tools is None else tools,
        "configuration": configuration,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
