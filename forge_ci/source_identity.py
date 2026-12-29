"""Verify the editable DevCore distribution from an isolated local interpreter."""

import json
import sys
import tomllib
from importlib import metadata, util
from pathlib import Path


def verify_source(root: Path) -> None:
    """Reject foreign environments, copied wheels and shadowed source packages."""
    directory = root / ".venv-quality"
    if (
        directory.is_symlink()
        or Path(sys.prefix).resolve() != directory
        or sys.prefix == sys.base_prefix
    ):
        raise ValueError("Use the repository .venv-quality interpreter")
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    installed = metadata.distribution("forge-ci")
    direct = json.loads(installed.read_text("direct_url.json") or "{}")
    if (
        project["name"] != "forge-ci"
        or installed.version != project["version"]
        or direct.get("dir_info", {}).get("editable") is not True
        or direct.get("url") != root.as_uri()
    ):
        raise ValueError("Expected this checkout's editable forge-ci distribution")
    for package in (
        "forge_ci",
        "forge_release",
        "forge_ci_engine",
        "forge_core",
        "forge_audit",
        "forge_design",
    ):
        spec = util.find_spec(package)
        if (
            not spec
            or not spec.submodule_search_locations
            or [Path(path).resolve() for path in spec.submodule_search_locations]
            != [root / package]
        ):
            raise ValueError(f"Foreign or shadowed engine package: {package}")


if __name__ == "__main__":
    try:
        verify_source(Path(__file__).resolve().parents[1])
    except (ValueError, OSError, metadata.PackageNotFoundError) as error:
        sys.exit(f"{error}. Run python -m forge_ci.bootstrap from the DevCore root.")
