# SPDX-License-Identifier: MIT
"""Parse dependency declarations and resolve selected project extras."""

import os
import re
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from forge_ci.revision_sources import git_source, local_path, wheel_source
from forge_core.qualification import normalize_extras

COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.IGNORECASE)
DIRECT = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9_.-]*)(?:\[[A-Za-z0-9_.-]+(?:,[A-Za-z0-9_.-]+)*\])?\s*@\s*(\S+)"
)


@dataclass(frozen=True)
class Dependency:
    """An active declaration and its installation target."""

    name: str
    target: str
    version: str = ""
    source: str = ""
    revision: str = ""
    optional: bool = False
    project_requirement: bool = False
    archive_sha256: str = ""


def normalize(name: str) -> str:
    """Normalize a Python distribution name according to PEP 503."""
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_requirement(value: str, *, optional: bool, extras: tuple[str, ...]) -> Dependency | None:
    """Read PEP 508 declarations and require full commit IDs for VCS sources."""
    direct = DIRECT.fullmatch(value)
    version = ""
    if direct:
        name, url = direct.groups()
    else:
        from packaging.requirements import InvalidRequirement, Requirement

        try:
            requirement = Requirement(value)
        except InvalidRequirement:
            raise ValueError("Invalid Python dependency declaration") from None
        environment = {"platform_system": "Android"} if is_termux() else {}
        if requirement.marker and not any(
            requirement.marker.evaluate({**environment, "extra": extra})
            for extra in extras or ("",)
        ):
            return None
        name, url = requirement.name, requirement.url
        version = str(requirement.specifier)
        extra_suffix = f"[{','.join(sorted(requirement.extras))}]" if requirement.extras else ""
        value = f"{name}{extra_suffix} @ {url}" if url else f"{name}{extra_suffix}{version}"
    source = revision = archive_sha256 = ""
    if url:
        if url.startswith("git+"):
            repository, _, revision = url[4:].rpartition("@")
            if not COMMIT.fullmatch(revision):
                raise ValueError(f"{name} requires an exact Git commit")
            source = git_source(repository, declaration=True)
        elif urlsplit(url).scheme == "https":
            source, archive_sha256 = wheel_source(url)
        else:
            source = local_path(url).as_uri()
        if any(char.isspace() or ord(char) < 32 for char in url):
            raise ValueError(f"Invalid source for {name}")
    return Dependency(
        normalize(name),
        value,
        version,
        source,
        revision.lower(),
        optional,
        archive_sha256=archive_sha256,
    )


def is_termux() -> bool:
    """Detect Android's Termux Python environment."""
    return bool(os.environ.get("TERMUX_VERSION") or "/com.termux/" in os.environ.get("PREFIX", ""))


def selected_extras(
    root: Path,
    explicit: list[str] | None = None,
    *,
    config: dict[str, object] | None = None,
) -> tuple[str, ...]:
    """Resolve explicit selections before repository defaults, including base-only."""
    if explicit is None:
        policy = root / "forge-ci.toml"
        if config is None:
            config = tomllib.loads(policy.read_text()) if policy.is_file() else {}
        consumer = config.get("consumer", {})
        if not isinstance(consumer, dict):
            raise ValueError("Expected a [consumer] table in forge-ci.toml")
        values = consumer.get("extras", [])
    else:
        values = explicit
    return normalize_extras(values)


def setup_extras(root: Path, explicit: list[str] | None) -> tuple[str, ...]:
    """Keep the legacy quality tool request separate from PEP 621 extras."""
    extras = selected_extras(root, explicit)
    if explicit and "quality" in extras:
        with (root / "pyproject.toml").open("rb") as stream:
            project = tomllib.load(stream).get("project", {})
        if "quality" not in project.get("optional-dependencies", {}):
            # Setup already provisions the pinned tools on every platform.
            return tuple(name for name in extras if name != "quality")
    return extras


def declarations(root: Path, extras: tuple[str, ...] = ()) -> dict[str, Dependency]:
    """Load project dependencies and the optional Forge runtime dependency group."""
    if not root.is_dir():
        raise ValueError("Dependency project directory does not exist")
    manifest = root / "pyproject.toml"
    if not manifest.is_file():
        if extras:
            raise ValueError("Selected extras require pyproject.toml")
        return {}
    try:
        with manifest.open("rb") as stream:
            data = tomllib.load(stream)
        project = data.get("project", {})
        groups = data.get("dependency-groups", {})
        optional = project.get("optional-dependencies", {})
        if set(extras) - optional.keys():
            raise ValueError(
                "Unknown project extra: " + ", ".join(sorted(set(extras) - optional.keys()))
            )
        sources = [
            (project.get("dependencies", []), False, True),
            *((optional[key], False, True) for key in extras),
            (groups.get("forge-runtime", []), False, False),
            (groups.get("forge-optional", []), True, False),
        ]
        result: dict[str, Dependency] = {}
        for values, optional_dependency, project_requirement in sources:
            if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                raise ValueError("Dependency declarations must be arrays of PEP 508 strings")
            for value in values:
                dep = parse_requirement(value, optional=optional_dependency, extras=extras)
                if dep is None:
                    continue
                previous = result.get(dep.name)
                if previous and (
                    previous.source,
                    previous.revision,
                    previous.version,
                    previous.archive_sha256,
                ) != (dep.source, dep.revision, dep.version, dep.archive_sha256):
                    raise ValueError(f"Conflicting declarations for {dep.name}")
                if previous is None or (not dep.optional and not previous.project_requirement):
                    result[dep.name] = replace(dep, project_requirement=project_requirement)
        return result
    except (AttributeError, TypeError, tomllib.TOMLDecodeError):
        raise ValueError("Invalid dependency manifest") from None
