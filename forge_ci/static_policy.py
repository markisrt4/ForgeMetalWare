"""Compare consumer static policy with trusted hosted constraints."""

import tomllib
from pathlib import Path

from forge_ci.policy import module_policy
from forge_release.registry import StaticRoots


def verify_static_policy(
    root: Path,
    module_root: str | StaticRoots,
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
    if isinstance(module_root, StaticRoots):
        if config.get("language", "python") != module_root.language:
            raise ValueError("Static policy mismatch: language")
        if module_root.native:
            native = config.get("native")
            if not isinstance(native, dict) or native.get("source_roots") != list(module_root.native):
                raise ValueError("Static policy mismatch: native.source_roots")
        if not module_root.modules:
            return
        if len(module_root.modules) == 1 and "module_roots" not in quality:
            module_root = module_root.modules[0]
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
    mode, _ = module_policy(quality)
    expected = {
        "module_root": module_root if isinstance(module_root, str) else None,
        "module_roots": None if isinstance(module_root, str) else list(module_root.modules),
        "module_exceptions": expected_exceptions,
    }
    for key, value in expected.items():
        actual = quality.get(key)
        if actual != value:
            raise ValueError(f"Static policy mismatch: quality.{key}")
    if (
        documentation.get("markdown_links") is not markdown_links
        or documentation.get("mermaid_legends") is not mermaid_legends
        or documentation.get("mermaid_legend_class") != legend_class
    ):
        raise ValueError("Static policy mismatch: Markdown or Mermaid")
    stages = quality.get("stages", [])
    required = {"docs"} if mode == "disabled" else {"docs", "size"}
    if not isinstance(stages, list) or not required.issubset(stages):
        raise ValueError("Static policy mismatch: required validation stages")
