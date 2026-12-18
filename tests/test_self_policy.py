"""Guard the engine checkout against release policy drift."""

import tomllib
from pathlib import Path

from forge_ci.policy import POLICY_VERSION, missing_stages


def test_engine_release_policy() -> None:
    root = Path(__file__).resolve().parents[1]
    config = tomllib.loads((root / "forge-ci.toml").read_text(encoding="utf-8"))
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert config["policy_version"] == POLICY_VERSION
    quality = config["quality"]
    assert not missing_stages(quality["stages"])
    assert set(quality["module_roots"]) == set(project["tool"]["setuptools"]["packages"])
    docs = config["documentation"]
    assert docs["interface_contracts"] and docs["markdown_links"] and docs["mermaid_legends"]
    assert docs["mermaid_legend_class"] == "forge-diagram-legend"
