"""Coordinate native and mixed-language correction publication."""

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from forge_ci.publish import Publication


def native_settings(config: dict[str, Any]) -> dict[str, Any]:
    """Isolate the native adapter when correcting a mixed project."""
    if config["language"] != "mixed":
        return config
    return {
        "schema_version": config.get("schema_version"),
        "language": "cpp",
        "native": config.get("native"),
    }


def publish_native_corrections(
    root: Path, config: dict[str, Any], *, include_existing: bool, run: Callable[..., int]
) -> int:
    """Publish one correction snapshot only after all language gates pass."""
    publication = Publication(root, include_existing=include_existing)
    native_config = native_settings(config)
    original_argv = sys.argv
    try:
        sys.argv = ["forge-ci", "--repo", str(root), "format"]
        status = run(_config=native_config)
        if status:
            return status
        if config["language"] == "mixed":
            python_config = {key: value for key, value in config.items() if key != "native"}
            python_config["language"] = "python"
            sys.argv = ["forge-ci", "--repo", str(root), "fix"]
            status = run(_config=python_config, _publication=publication)
            if status:
                return status
        else:
            publication.capture()
        sys.argv = ["forge-ci", "--repo", str(root), "--profile", "full", "validate"]
        status = run(_config=native_config)
        if status:
            return status
        return publication.finish()
    finally:
        sys.argv = original_argv
