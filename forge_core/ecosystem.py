"""Resolve explicit ecosystem policy and local platform requirements."""

import os
import re
import tomllib
from pathlib import Path
from typing import Any

from packaging.version import Version

Record = dict[str, Any]
CHANNELS = ("stable", "candidate")


def location(kind: str = "data") -> Path:
    """Locate persistent user state independently of the current checkout."""
    default = {"data": ".local/share", "config": ".config", "cache": ".cache"}[kind]
    base = Path(os.getenv(f"XDG_{kind.upper()}_HOME") or Path.home() / default)
    if not base.is_absolute():
        raise ValueError("XDG locations must be absolute")
    return base / "forgemetalware"


def profiles() -> dict[str, Path]:
    """Discover bundled profiles and explicit user overrides."""
    return {
        path.stem: path
        for directory in (Path(__file__).with_name("profiles"), location("config") / "profiles")
        for path in directory.glob("*.toml")
    }


def requirements(*contracts: Record) -> Record:
    """Intersect inclusive bounds and reject conflicts before selecting tools."""
    lower = Version("0")
    upper = exact = None
    channel = "stable"
    for item in contracts:
        if not isinstance(item, dict) or item.keys() - {"minimum", "maximum", "exact", "channel"}:
            raise ValueError("Unsupported platform contract")
        if "channel" in item:
            channel = item["channel"]
        if channel not in CHANNELS:
            raise ValueError("Invalid platform channel")
        for key in ("minimum", "maximum", "exact"):
            if key not in item:
                continue
            value = Version(item[key])
            if key == "minimum":
                lower = max(lower, value)
            elif key == "maximum":
                upper = min(upper, value) if upper else value
            elif exact and exact != value:
                raise ValueError("Conflicting exact versions")
            else:
                exact = value
    if (upper and upper < lower) or (exact and (exact < lower or (upper and exact > upper))):
        raise ValueError("Conflicting platform requirements")
    return {
        "minimum": str(lower),
        "channel": channel,
        **({"maximum": str(upper)} if upper else {}),
        **({"exact": str(exact)} if exact else {}),
    }


def profile(name: str | None = None) -> Record:
    """Only user-selected profiles may supply a hosted destination."""
    key = name or os.getenv("FORGE_PROFILE") or "standalone"
    path = profiles().get(key)
    if not path:
        raise ValueError("Unknown ecosystem profile")
    data = tomllib.loads(path.read_text())
    if not data.get("name") or data.get("provider", "local") not in {"local", "github"}:
        raise ValueError("Invalid ecosystem identity or provider")
    if data.get("provider") == "github" and not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", data.get("owner", "")
    ):
        raise ValueError("GitHub requires an owner")
    if "distribution" in data and not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_-][A-Za-z0-9_.-]*", data["distribution"]
    ):
        raise ValueError("Invalid distribution source")
    if data.get("discovery", "explicit") not in {"explicit", "organization"}:
        raise ValueError("Unknown repository discovery mode")
    if data.get("policy", {}).get("approval", "exact") != "exact":
        raise ValueError("Only exact approval is supported")
    for channel, ref in data.get("channels", {}).items():
        if channel not in CHANNELS or not isinstance(ref, str) or not ref or ".." in ref:
            raise ValueError("Invalid channel mapping")
    required = data.get("policy", {}).get("qualification", [])
    if not isinstance(required, list) or any(not isinstance(item, str) for item in required):
        raise ValueError("Qualification must list required workflow filenames")
    for repo, settings in data.get("repositories", {}).items():
        if not re.fullmatch(r"[\w-][\w.-]*", repo) or not isinstance(settings, dict):
            raise ValueError("Invalid repository profile")
        deps = settings.get("dependencies", [])
        if not isinstance(deps, list) or any(not isinstance(item, str) for item in deps):
            raise ValueError("Invalid dependencies")
        if not data.get("registry") and any(item not in data["repositories"] for item in deps):
            raise ValueError("Unknown consumer dependency")
    requirements(data.get("platform", {}))
    return data


def contract(root: Path, policy: Record) -> Record:
    """Read the independent contract without changing legacy schema validation."""
    path = root / "forge.toml"
    if path.is_symlink():
        raise ValueError("Unsafe forge.toml")
    local = tomllib.loads(path.read_text())["platform"] if path.exists() else {}
    return requirements(policy.get("platform", {}), local)


def compatible(version: str, limits: Record) -> bool:
    """Compare an installed version against every constraint."""
    value = Version(version)
    return (
        value >= Version(limits["minimum"])
        and ("maximum" not in limits or value <= Version(limits["maximum"]))
        and ("exact" not in limits or value == Version(limits["exact"]))
    )
