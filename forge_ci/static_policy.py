"""Compare consumer static policy with trusted hosted constraints."""

import tomllib
from pathlib import Path

from forge_ci.policy import DEFAULT_MODULE_LIMIT


def verify_static_policy(
    root: Path,
    module_root: str,
    docs: str,
    exceptions: str,
    *,
    doxygen: bool | None = None,
    interfaces: bool | None = None,
    markdown_links: bool = True,
    mermaid_legends: bool = True,
    legend_class: str = "forge-diagram-legend",
) -> None:
    """Reject consumer policy drift without excluding independent doc checks."""
    config_path = root / "forge-ci.toml"
    if config_path.is_symlink() or not config_path.is_file():
        raise ValueError("Unsafe or missing consumer configuration")
    with config_path.open("rb") as stream:
        config = tomllib.load(stream)
    quality = config.get("quality", {})
    documentation = config.get("documentation", {})
    if not isinstance(quality, dict) or not isinstance(documentation, dict):
        raise TypeError("Invalid consumer static configuration")
    expected_doxygen = docs == "docstrings" if doxygen is None else doxygen
    expected_interfaces = docs == "interfaces" if interfaces is None else interfaces
    legacy_root = config.get("doxygen_root")
    if legacy_root is not None and legacy_root != module_root:
        raise ValueError("Static policy mismatch: doxygen_root")
    actual_doxygen = documentation.get("doxygen_docstrings", legacy_root is not None)
    actual_interfaces = documentation.get("interface_contracts", False)
    if type(actual_doxygen) is not bool or actual_doxygen is not expected_doxygen:
        raise ValueError("Static policy mismatch: doxygen_docstrings")
    if type(actual_interfaces) is not bool or actual_interfaces is not expected_interfaces:
        raise ValueError("Static policy mismatch: interface_contracts")
    if legacy_root is not None and not actual_doxygen:
        raise ValueError("Static policy mismatch: doxygen_root")
    expected_exceptions = "forge-ci-exceptions.toml" if exceptions == "true" else None
    expected = {
        "module_root": module_root,
        "max_module_lines": DEFAULT_MODULE_LIMIT,
        "module_exceptions": expected_exceptions,
    }
    for key, value in expected.items():
        actual = quality.get(key, DEFAULT_MODULE_LIMIT if key == "max_module_lines" else None)
        if actual != value:
            raise ValueError(f"Static policy mismatch: quality.{key}")
    if "module_roots" in quality:
        raise ValueError("Static policy mismatch: multiple module roots")
    if (
        documentation.get("markdown_links") is not markdown_links
        or documentation.get("mermaid_legends") is not mermaid_legends
        or documentation.get("mermaid_legend_class") != legend_class
    ):
        raise ValueError("Static policy mismatch: Markdown or Mermaid")
    stages = quality.get("stages", [])
    if not isinstance(stages, list) or not {"docs", "size"}.issubset(stages):
        raise ValueError("Static policy mismatch: required validation stages")
