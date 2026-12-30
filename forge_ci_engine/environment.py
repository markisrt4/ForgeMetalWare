"""Fingerprint the installed validation environment."""

import hashlib
import json
import sys
import tomllib
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any

from forge_core.toolchain import tool_versions


def _includes(arguments: list[str]) -> list[str]:
    """Identify both joined and separate pip requirement and constraint paths."""
    paths: list[str] = []
    for index, argument in enumerate(arguments):
        if argument in {"-r", "-c", "--requirement", "--constraint"}:
            paths.extend(arguments[index + 1 : index + 2])
        elif argument.startswith(("--requirement=", "--constraint=")):
            paths.append(argument.partition("=")[2])
        elif argument.startswith(("-r", "-c")):
            paths.append(argument[2:])
    return paths


def _dependency_files(settings: dict[str, Any]) -> list[str]:
    """Collect repository inputs shared by receipt, cache and release fingerprints."""
    names = [
        "pyproject.toml",
        "ci/forge.lock",
        "setup.cfg",
        "setup.py",
        "uv.lock",
        "poetry.lock",
        "Pipfile.lock",
        "pdm.lock",
        "requirements.txt",
        "constraints.txt",
    ]
    consumer = settings.get("consumer", {})
    if not isinstance(consumer, dict):
        raise ValueError("Expected a consumer table")
    provision = consumer.get("provision", {})
    for table in (settings.get("environment", {}), provision):
        if not isinstance(table, dict):
            raise ValueError("Expected a provisioning table")
        if isinstance(table.get("constraints"), str):
            names.append(table["constraints"])
    for key in ("requirements", "termux_requirements"):
        arguments = provision.get(key, [])
        if not isinstance(arguments, list) or not all(isinstance(arg, str) for arg in arguments):
            raise ValueError("Invalid provisioning requirements")
        names.extend(_includes(arguments))
    commands = consumer.get("setup", [])
    if not isinstance(commands, list):
        raise ValueError("Invalid consumer setup commands")
    for command in commands:
        if not isinstance(command, list) or not all(isinstance(arg, str) for arg in command):
            raise ValueError("Invalid consumer setup command")
        # Hook arguments are opaque. Never execute them or interpret inline shell code.
        for arg in command:
            if arg == "-c":
                break
            if not arg.startswith("-") and ("/" in arg or "." in arg):
                names.append(arg)
    return names


def fingerprint(
    root: Path,
    *,
    tools: dict[str, str] | None = None,
    portable: bool = False,
    selection: tuple[str, ...] | None = None,
    provisioning: Callable[[Path, dict[str, Any]], dict[str, Any]] | None = None,
) -> str:
    """Bind execution and portable release evidence to the complete policy by default.

    Only the local provisioning receipt supplies a validated policy projection.
    """
    if portable and provisioning is not None:
        raise ValueError("Portable evidence requires the complete execution policy")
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
    policy = root / "forge-ci.toml"
    settings: dict[str, Any] = {}
    if policy.is_file():
        raw = policy.read_bytes()
        settings = tomllib.loads(raw.decode("utf-8"))
        if provisioning is None:
            configuration[policy.name] = hashlib.sha256(raw).hexdigest()
    identity = provisioning(root, settings) if provisioning is not None else None
    names = _dependency_files(settings)
    checkout = root.resolve()
    seen: set[Path] = set()
    while names:
        path = (root / names.pop()).resolve()
        if path in seen or not path.is_relative_to(checkout) or not path.is_file():
            continue
        seen.add(path)
        content = path.read_bytes()
        configuration[path.relative_to(checkout).as_posix()] = hashlib.sha256(content).hexdigest()
        if path.suffix in {".txt", ".in"}:
            for line in content.decode(errors="replace").splitlines():
                parts = line.split("#", 1)[0].strip().replace("=", " ", 1).split()
                if parts and parts[0].startswith(("-r", "-c", "--requirement", "--constraint")):
                    names.extend(str(path.parent / name) for name in _includes(parts))
    payload = {
        "selection": selection,
        "python": sys.version,
        "prefix": "" if portable else sys.prefix,
        "packages": packages,
        "tools": tool_versions() if tools is None else tools,
        "configuration": configuration,
    }
    if identity is not None:
        # Domain separation deliberately invalidates unversioned whole-file receipts.
        payload["provisioning-v2"] = identity
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
