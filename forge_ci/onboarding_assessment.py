"""Assess repository standards without running untrusted consumer code."""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from pathlib import Path
from typing import Any

from forge_ci.interface_docs import documentation_errors as interface_errors
from forge_ci_engine import check_markdown_links
from forge_ci_engine.check_docstrings import documentation_errors, documentation_fixes
from forge_ci_engine.check_mermaid_legends import has_legend, iter_markdown


def _finding(rule: str, detail: str, *, fixable: bool = False) -> dict[str, object]:
    """Represent one actionable standards violation."""
    return {"rule": rule, "detail": detail, "automatic": fixable}


def _diagnostic_identity(error: str) -> str:
    """Ignore source line shifts while retaining file, symbol and violation."""
    return re.sub(r":\d+: ", ": ", error, count=1)


def assess(
    checkout: Path,
    *,
    module_root: str | None = None,
    module_roots: list[str] | None = None,
    docs: str | None = None,
) -> dict[str, Any]:
    """Read a checkout and classify applicable gates and safe documentation edits."""
    root = checkout.resolve()
    if not root.is_dir():
        raise ValueError("Checkout does not exist")
    config_path = root / "forge-ci.toml"
    config: dict[str, Any] = {}
    if config_path.is_symlink():
        raise ValueError("Unsafe consumer configuration")
    if config_path.is_file():
        config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    quality = config.get("quality", {})
    documentation = config.get("documentation", {})
    if not isinstance(quality, dict) or not isinstance(documentation, dict):
        raise TypeError("Invalid consumer configuration tables")
    language = config.get("language", "python" if (root / "pyproject.toml").exists() else "unknown")
    if language not in {"python", "c", "cpp", "mixed", "unknown"}:
        raise ValueError("Unsupported language")
    source = module_root or quality.get("module_root") or config.get("doxygen_root")
    sources = module_roots or ([source] if source else quality.get("module_roots", []))
    if not isinstance(sources, list) or not all(isinstance(item, str) and item for item in sources):
        raise ValueError("Invalid module roots")
    if docs is not None and docs not in {"docstrings", "interfaces", "both", "none"}:
        raise ValueError("Unsupported documentation mode")
    doxygen = documentation.get("doxygen_docstrings", bool(config.get("doxygen_root")))
    interfaces = documentation.get("interface_contracts", False)
    if type(doxygen) is not bool or type(interfaces) is not bool:
        raise ValueError("Invalid documentation requirements")
    if docs == "none":
        doxygen = False
        interfaces = False
    elif docs == "docstrings":
        doxygen = True
    elif docs == "interfaces":
        interfaces = True
    elif docs == "both":
        doxygen = True
        interfaces = True
    docs_mode = (
        "both"
        if doxygen and interfaces
        else "docstrings"
        if doxygen
        else "interfaces"
        if interfaces
        else "none"
    )
    rules = [
        "markdown_links",
        "mermaid_legends",
        "module_size",
        "dependency_provisioning",
        "CI_workflows",
    ]
    if language in {"python", "mixed"}:
        rules += ["ruff_check", "ruff_format", "mypy_strict", "pytest", "package_build"]
        if doxygen:
            rules += ["doxygen_docstrings"]
        if interfaces:
            rules += ["interface_contracts"]
    if language in {"c", "cpp", "mixed"}:
        rules += [
            "native_format",
            "native_static_analysis",
            "native_build",
            "native_tests",
            "native_docs",
        ]
    findings: list[dict[str, object]] = []
    if not config_path.is_file():
        findings.append(_finding("configuration", "Missing forge-ci.toml"))
    if language in {"python", "mixed"} and not (root / "pyproject.toml").is_file():
        findings.append(_finding("dependency_provisioning", "Missing pyproject.toml"))
    if not (root / ".github/workflows/forge-quality.yml").is_file():
        findings.append(_finding("CI_workflows", "Missing shared quality workflow"))
    if language in {"c", "cpp", "mixed"}:
        native = config.get("native", {})
        if not isinstance(native, dict) or not native.get("source_roots"):
            findings.append(_finding("native_configuration", "Missing native source roots"))
        documentation_config = native.get("documentation") if isinstance(native, dict) else None
        if not isinstance(documentation_config, dict):
            findings.append(_finding("native_docs", "Missing native Doxygen policy"))
        else:
            config_name = documentation_config.get("config")
            if not isinstance(config_name, str) or not config_name:
                findings.append(_finding("native_docs", "Missing Doxygen config path"))
            else:
                doxygen_file = (root / config_name).resolve()
                if (
                    Path(config_name).is_absolute()
                    or not doxygen_file.is_relative_to(root)
                    or not doxygen_file.is_file()
                ):
                    findings.append(_finding("native_docs", "Invalid Doxygen config"))
    if language in {"python", "mixed"} and doxygen and not sources:
        findings.append(_finding("module_root", "Doxygen checks require a source root"))
    for source in sources if language in {"python", "mixed"} else []:
        target = (root / source).resolve()
        if (
            Path(source).is_absolute()
            or target != root / source
            or not target.is_relative_to(root)
            or not target.is_dir()
        ):
            findings.append(_finding("module_root", f"Invalid module root: {source}"))
        elif doxygen:
            existing_errors = documentation_errors(target)
            proposed = {
                path: documentation_fixes(path, root=target)
                for path in sorted(target.rglob("*.py"))
            }
            revised_errors = {
                _diagnostic_identity(error)
                for error in documentation_errors(target, proposed=proposed)
            }
            for error in existing_errors:
                findings.append(
                    _finding(
                        "doxygen_docstrings",
                        error,
                        fixable=_diagnostic_identity(error) not in revised_errors,
                    )
                )
    if language in {"python", "mixed"} and interfaces:
        errors, _ = interface_errors(root)
        findings.extend(_finding("interface_contracts", error) for error in errors)
    legend_class = documentation.get("mermaid_legend_class", "forge-diagram-legend")
    if not isinstance(legend_class, str) or not legend_class.strip():
        raise ValueError("Invalid Mermaid legend class")
    for path in iter_markdown(root):
        content = path.read_text(encoding="utf-8")
        if "```mermaid" in content and not has_legend(content, legend_class):
            findings.append(
                _finding(
                    "mermaid_legends",
                    f"{path.relative_to(root)}: missing {legend_class}",
                )
            )
    link_errors, _, _, _ = check_markdown_links.inspect_links(root)
    findings.extend(_finding("markdown_links", error) for error in link_errors)
    return {
        "checkout": str(root),
        "language": language,
        "profile": config.get("profile", "unspecified"),
        "documentation": docs_mode,
        "requirements": rules,
        "findings": findings,
        "summary": {
            "violations": len(findings),
            "automatically_correctable": sum(bool(x["automatic"]) for x in findings),
            "semantic_review": sum(not bool(x["automatic"]) for x in findings),
        },
        "certified": False,
    }


def main(arguments: list[str] | None = None) -> int:
    """Print a machine-readable assessment and use nonzero status for findings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--module-root")
    parser.add_argument("--docs", choices=("docstrings", "interfaces", "both", "none"))
    args = parser.parse_args(arguments)
    report = assess(args.checkout, module_root=args.module_root, docs=args.docs)
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(bool(report["findings"]))


if __name__ == "__main__":
    raise SystemExit(main())
