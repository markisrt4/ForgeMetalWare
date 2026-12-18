"""Select published hosted Python builds for the exact consumer manifest."""

import json
import re
import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from packaging.specifiers import SpecifierSet

SUPPORTED_MINORS = (11, 12, 13)


def available_versions(catalog: Path, ubuntu: str) -> Iterable[tuple[int, int]]:
    """Yield minor and patch numbers for stable Linux x64 runner artifacts."""
    for entry in json.loads(catalog.read_text(encoding="utf-8")):
        version = re.fullmatch(r"3\.([0-9]+)\.([0-9]+)", entry["version"])
        if version is None or entry["stable"] is not True:
            continue
        if any(
            artifact["platform"] == "linux"
            and artifact["arch"] == "x64"
            and artifact.get("platform_version") == ubuntu
            for artifact in entry["files"]
        ):
            yield int(version[1]), int(version[2])


def supported_versions(manifest: Path, repository: str, catalog: Path, ubuntu: str) -> list[str]:
    """Choose the highest compatible published patch for each permitted minor."""
    project: dict[str, Any] = {}
    if manifest.is_file():
        with manifest.open("rb") as stream:
            project = tomllib.load(stream).get("project", {})
    elif repository != "OpenRoadCode":
        raise ValueError(f"Missing hosted Python manifest for {repository}: {manifest}")
    if not isinstance(project, dict):
        raise TypeError("project must be a table")
    declared = project.get("requires-python", "")
    if not isinstance(declared, str):
        raise TypeError("project.requires-python must be a string")
    requirement = SpecifierSet(declared)
    minors = (12,) if repository == "OpenRoadCode" else SUPPORTED_MINORS
    selected: dict[int, int] = {}
    for minor, patch in available_versions(catalog, ubuntu):
        if minor in minors and requirement.contains(f"3.{minor}.{patch}"):
            selected[minor] = max(patch, selected.get(minor, -1))
    if not selected:
        policy = requirement or "the repository policy"
        raise ValueError(
            f"No hosted Python versions satisfy {policy} for {repository} on Ubuntu {ubuntu} x64"
        )
    return [f"3.{minor}.{selected[minor]}" for minor in sorted(selected)]


if __name__ == "__main__":
    manifest, repository, catalog, ubuntu = sys.argv[1:]
    versions = supported_versions(Path(manifest), repository, Path(catalog), ubuntu)
    print(json.dumps(versions))
