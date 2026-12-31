"""Parse the Python consumer policy and construct its static validation plan."""

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from forge_ci.gui_display import GuiConfig
from forge_ci.policy import (
    DEFAULT_FAULTHANDLER_TIMEOUT,
    DEFAULT_LOG_RETENTION,
    DEFAULT_TEST_TIMEOUT,
    DOCUMENTATION_CHECKS,
    POLICY_VERSION,
    TOOL_VERSIONS,
    effective_severity,
    module_policy,
    severity_options,
    validation_stages,
)
from forge_ci.static_commands import markdown, mermaid, validator
from forge_ci_engine.parallel import worker_policy


@dataclass(frozen=True)
class PythonPolicy:
    """Validated settings consumed by local and generated policy preflight."""

    strict: bool
    application: bool
    formatting: str
    stages: list[str]
    architecture: list[list[str]]
    size: list[list[str]]
    docs: list[list[str]]
    diagnostics: dict[str, Any]
    testing: dict[str, Any]
    retention: int
    always_run: list[str]
    gui: GuiConfig | None
    discovery: str
    provisioning: dict[str, Any]
    constraint_path: Path | None

    @property
    def requires_build(self) -> bool:
        """Determine whether setup must install the packaging frontend."""
        return not self.application or "build" in self.stages


def parse_python_policy(
    root: Path,
    config: dict[str, Any],
    parser: argparse.ArgumentParser,
    *,
    action: str = "validate",
    planned_manifest: bool = False,
    profile_name: str = "smart",
    severity: dict[str, str] | None = None,
) -> PythonPolicy:
    """Validate settings before any tool, correction or test is executed."""
    severity = severity or {}
    if (
        type(config.get("schema_version")) is not int
        or config["schema_version"] != 1
        or config.get("language") != "python"
        or config.keys()
        - {
            "schema_version",
            "language",
            "doxygen_root",
            "consumer",
            "documentation",
            "environment",
            "testing",
            "diagnostics",
            "quality",
            "policy_version",
            "profile",
        }
    ):
        parser.error("Invalid Python configuration schema")
    policy_version = config.get("policy_version", 0)
    if type(policy_version) is not int or policy_version not in (0, POLICY_VERSION):
        parser.error("Unsupported policy_version")
    strict = policy_version == POLICY_VERSION
    profile = config.get("profile", "library")
    if profile not in ("library", "application"):
        parser.error("Invalid Python profile")
    application = profile == "application"
    quality = config.get("quality", {})
    if not isinstance(quality, dict) or quality.keys() - {
        "formatting",
        "module_root",
        "module_roots",
        "max_module_lines",
        "module_review",
        "module_size",
        "max_complexity",
        "module_exceptions",
        "stages",
        "architecture_checks",
    }:
        parser.error("Invalid quality configuration")
    try:
        levels = effective_severity({"quality": quality, "severity": severity}, profile_name)
    except ValueError as exc:
        parser.error(str(exc))
    formatting = {"warning": "advisory", "error": "required", "disabled": "disabled"}[
        levels["formatting"]
    ]
    if profile_name == "release" and not strict:
        parser.error("Release validation requires mandatory policy")
    try:
        stages = validation_stages(quality, strict=strict, application=application)
    except ValueError as error:
        parser.error(str(error))
    architecture: list[list[str]] = []
    checks = quality.get("architecture_checks", [])
    if not isinstance(checks, list):
        parser.error("architecture_checks must be a list")
    for check in checks:
        if (
            not isinstance(check, list)
            or not check
            or any(not isinstance(arg, str) or not arg for arg in check)
        ):
            parser.error("Architecture checks require a script and optional arguments")
        script = (root / check[0]).resolve()
        if (
            Path(check[0]).is_absolute()
            or not script.is_relative_to(root / "ci")
            or script.suffix != ".py"
            or not script.is_file()
        ):
            parser.error("Architecture scripts must be Python files inside ci/")
        command = [sys.executable, str(script), *check[1:]]
        if command not in architecture:
            architecture.append(command)
    size: list[list[str]] = []
    module_root = quality.get("module_root")
    module_roots = quality.get("module_roots")
    if module_roots is not None:
        if module_root is not None:
            parser.error("Configure module_root or module_roots, not both")
        if not isinstance(module_roots, list) or not module_roots:
            parser.error("module_roots must be a nonempty list")
    else:
        module_roots = [] if module_root is None else [module_root]
    try:
        mode, limit = module_policy(quality)
    except ValueError as error:
        parser.error(str(error))
    complexity = quality.get("max_complexity")
    if complexity is not None and (type(complexity) is not int or complexity < 1):
        parser.error("max_complexity must be a positive integer")
    if (quality.get("module_review") or complexity is not None) and not module_roots:
        parser.error("Maintainability settings require source roots")
    source_roots: list[Path] = []
    for module_root in module_roots:
        if not isinstance(module_root, str) or not module_root:
            parser.error("module_root must be a relative directory")
        source_root = (root / module_root).resolve()
        if (
            Path(module_root).is_absolute()
            or not source_root.is_relative_to(root)
            or not source_root.is_dir()
        ):
            parser.error("module_root must be inside the repository")
        if any(
            source_root.is_relative_to(previous) or previous.is_relative_to(source_root)
            for previous in source_roots
        ):
            parser.error("Module roots must not overlap")
        source_roots.append(source_root)
    if source_roots:
        command = validator(
            "forge_ci.module_size", "--max-lines", str(limit), "--scope-root", str(root)
        )
        for source_root in source_roots:
            command.extend(["--root", str(source_root)])
        if "module_roots" in quality:
            command.extend(["--repository-root", str(root)])
        if mode == "advisory":
            command.extend(["--advisory", "--report-warning"])
        size = [command]
        if complexity is not None:
            size.append(
                [
                    "ruff",
                    "check",
                    "--isolated",
                    "--select",
                    "C901",
                    "--config",
                    f"lint.mccabe.max-complexity={complexity}",
                    *[str(path) for path in source_roots],
                ]
            )
    exception_file = quality.get("module_exceptions")
    if exception_file is not None and mode != "disabled":
        if not isinstance(exception_file, str) or not size:
            parser.error("Module exceptions require a configured source root")
        exception_path = (root / exception_file).resolve()
        if (
            Path(exception_file).is_absolute()
            or not exception_path.is_relative_to(root)
            or not exception_path.is_file()
        ):
            parser.error("Module exceptions must be a file inside the repository")
        size[0].extend(["--exceptions", str(exception_path)])
    diagnostics = config.get("diagnostics", {})
    if not isinstance(diagnostics, dict) or diagnostics.keys() - {
        "persist_logs",
        "clipboard_on_failure",
        "retention_days",
    }:
        parser.error("Invalid diagnostics configuration")
    for key in ("persist_logs", "clipboard_on_failure"):
        if type(diagnostics.get(key, True)) is not bool:
            parser.error(f"{key} must be a boolean")
    retention = diagnostics.get("retention_days", DEFAULT_LOG_RETENTION)
    if type(retention) is not int or retention < 0:
        parser.error("retention_days must be a nonnegative integer")
    testing = config.get("testing", {})
    if not isinstance(testing, dict) or testing.keys() - {
        "parallel",
        "incremental",
        "always_run",
        "exclusive",
        "distribution",
        "max_workers",
        "worker_mib",
        "local_timeout",
        "faulthandler_timeout",
        "timeout",
        "verbose",
        "discovery",
        "gui",
    }:
        parser.error("Invalid testing configuration")
    always_run = testing.get("always_run", [])
    if not isinstance(always_run, list) or not all(isinstance(p, str) and p for p in always_run):
        parser.error("testing.always_run requires a list of pytest node patterns")
    try:
        worker_policy(testing)
    except ValueError as error:
        parser.error(str(error))
    if not isinstance(testing.get("incremental", True), bool):
        parser.error("testing.incremental requires a boolean")
    gui = GuiConfig.parse(testing["gui"]) if "gui" in testing else None
    discovery = testing.get("discovery", "default")
    if discovery not in ("default", "colocated"):
        parser.error("Invalid test discovery mode")
    if strict:
        testing.setdefault("faulthandler_timeout", DEFAULT_FAULTHANDLER_TIMEOUT)
        testing.setdefault("timeout", DEFAULT_TEST_TIMEOUT)
        testing.setdefault("verbose", True)
        diagnostics.setdefault("persist_logs", True)
        if (
            testing["timeout"] != DEFAULT_TEST_TIMEOUT
            or testing["faulthandler_timeout"] != DEFAULT_FAULTHANDLER_TIMEOUT
            or testing["verbose"] is not True
            or diagnostics["persist_logs"] is not True
            or diagnostics.get("clipboard_on_failure", True) is not True
            or retention != DEFAULT_LOG_RETENTION
        ):
            parser.error("Policy requires standard testing and diagnostics")
    for key in ("faulthandler_timeout", "timeout", "local_timeout"):
        value = testing.get(key, 0)
        if type(value) is not int or value < 0:
            parser.error(f"{key} must be a nonnegative integer")
    if type(testing.get("verbose", False)) is not bool:
        parser.error("verbose must be a boolean")
    provisioning = config.get("environment", {})
    if not isinstance(provisioning, dict) or provisioning.keys() - {
        "termux_no_deps",
        "constraints",
    }:
        parser.error("Invalid environment configuration")
    if type(provisioning.get("termux_no_deps", False)) is not bool:
        parser.error("termux_no_deps must be a boolean")
    constraints = provisioning.get("constraints")
    constraint_path: Path | None = None
    if constraints is not None:
        if not isinstance(constraints, str) or not constraints:
            parser.error("constraints must be a relative file path")
        constraint_path = (root / constraints).resolve()
        if (
            Path(constraints).is_absolute()
            or not constraint_path.is_relative_to(root)
            or not constraint_path.is_file()
        ):
            parser.error("constraints must be a file inside the repository")
    documentation = config.get("documentation", {})
    if not isinstance(documentation, dict):
        parser.error("Invalid documentation configuration")
    docs_root = config.get("doxygen_root")
    doxygen_enabled = documentation.get("doxygen_docstrings")
    if doxygen_enabled is not None and type(doxygen_enabled) is not bool:
        parser.error("doxygen_docstrings must be a boolean")
    if doxygen_enabled is False and docs_root is not None:
        parser.error("doxygen_docstrings conflicts with doxygen_root")
    if doxygen_enabled is True and docs_root is None and not source_roots:
        parser.error("doxygen_docstrings requires quality.module_root or module_roots")
    docs: list[list[str]] = []
    if docs_root is not None:
        if not isinstance(docs_root, str) or not docs_root:
            parser.error("doxygen_root must be a nonempty relative path")
        source = (root / docs_root).resolve()
        if Path(docs_root).is_absolute() or not source.is_relative_to(root) or not source.is_dir():
            parser.error("doxygen_root must be a directory inside the repository")
        docs = [
            validator(
                "forge_ci_engine.check_docstrings",
                "--root",
                str(source),
                "--scope-root",
                str(root),
            )
        ]
    elif doxygen_enabled:
        docs = [
            validator(
                "forge_ci_engine.check_docstrings",
                "--root",
                str(source),
                "--scope-root",
                str(root),
            )
            for source in source_roots
        ]
    documentation = config.get("documentation", {})
    if not isinstance(documentation, dict) or documentation.keys() - {
        "markdown_links",
        "mermaid_legends",
        "mermaid_legend_class",
        "doxygen_generate",
        "doxygen_version",
        "doxygen_config",
        "interface_contracts",
        "doxygen_docstrings",
    }:
        parser.error("Invalid documentation configuration")
    for key in ("markdown_links", "mermaid_legends", "doxygen_generate"):
        if type(documentation.get(key, False)) is not bool:
            parser.error(f"{key} must be a boolean")
    if type(documentation.get("interface_contracts", False)) is not bool:
        parser.error("interface_contracts must be a boolean")
    if documentation.get("interface_contracts"):
        docs.append(validator("forge_ci.interface_docs", "--root", str(root)))
    if documentation.get("markdown_links"):
        docs.append(markdown(root))
    if documentation.get("mermaid_legends"):
        legend = documentation.get("mermaid_legend_class")
        if not isinstance(legend, str) or not legend.strip():
            parser.error("mermaid_legend_class is required")
        docs.append(mermaid(root, legend))
    if action == "docs-build":
        if not documentation.get("doxygen_generate"):
            parser.error("Doxygen generation is not enabled")
        version = documentation.get("doxygen_version")
        filename = documentation.get("doxygen_config", "Doxyfile")
        if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            parser.error("Configure an exact Doxygen version")
        if strict and version != TOOL_VERSIONS["doxygen"]:
            parser.error("Policy requires the pinned Doxygen version")
        if not isinstance(filename, str):
            parser.error("Invalid Doxygen configuration path")
        doxyfile = (root / filename).resolve()
        if (
            Path(filename).is_absolute()
            or not doxyfile.is_relative_to(root)
            or not doxyfile.is_file()
        ):
            parser.error("Doxygen configuration must be inside the repository")
        docs.append(
            [
                sys.executable,
                "-I",
                "-m",
                "forge_ci.doxygen",
                version,
                str(doxyfile),
            ]
        )
    for command in docs:
        if any(module in command for module in DOCUMENTATION_CHECKS):
            command.extend(["--severity", *severity_options(severity)])
    if strict and action in {"validate", "fix"}:
        if not (docs_root or doxygen_enabled or documentation.get("interface_contracts")) or (
            not size and mode != "disabled"
        ):
            parser.error("Policy requires Doxygen validation and quality.module_root")
        if not documentation.get("markdown_links") or not documentation.get("mermaid_legends"):
            parser.error("Policy requires Markdown and Mermaid validation")
        if documentation.get("mermaid_legend_class") != "forge-diagram-legend":
            parser.error("Policy requires the forge-diagram-legend class")
    if action in {"validate", "fix"} and "stages" in quality:
        if "docs" in stages and not docs:
            parser.error("Explicit docs stage requires a documentation validator")
        if "size" in stages and not size and mode != "disabled":
            parser.error("Explicit size stage requires quality.module_root")
    if action == "docs" and not docs:
        parser.error("Configure at least one documentation validator")
    if mode == "disabled":
        size = size[1:]
        if not size and "size" in stages:
            stages = [stage for stage in stages if stage != "size"]
    if not planned_manifest and not (root / "pyproject.toml").is_file():
        parser.error("Repository must contain pyproject.toml")
    return PythonPolicy(
        strict=strict,
        application=application,
        formatting=formatting,
        stages=stages,
        architecture=architecture,
        size=size,
        docs=docs,
        diagnostics=diagnostics,
        testing=testing,
        retention=retention,
        always_run=always_run,
        gui=gui,
        discovery=discovery,
        provisioning=provisioning,
        constraint_path=constraint_path,
    )
