"""Shared Python quality policy and tool version requirements."""

import argparse
from typing import Any, Final

from forge_core.documentation import DOCUMENTATION_WARNING, documentation_status

__all__ = [
    "DEFAULT_FAULTHANDLER_TIMEOUT",
    "DEFAULT_LOG_RETENTION",
    "DEFAULT_MODULE_LIMIT",
    "DEFAULT_TEST_TIMEOUT",
    "DOCUMENTATION_CHECKS",
    "DOCUMENTATION_WARNING",
    "MANDATORY_STAGES",
    "POLICY_VERSION",
    "TOOL_VERSIONS",
    "documentation_status",
    "effective_severity",
    "warning_codes",
    "missing_stages",
    "module_policy",
    "severity_options",
    "validate_severity",
    "validation_stages",
]

POLICY_VERSION: Final = 1
TOOL_VERSIONS: Final = {
    "ruff": "0.17.6",
    "mypy": "2.4.1",
    "pytest": "9.2.0",
    "doxygen": "1.15.0",
}
MANDATORY_STAGES: Final = (
    "check",
    "types",
    "docs",
    "size",
    "test",
    "build",
)
DEFAULT_MODULE_LIMIT: Final = 500
DEFAULT_TEST_TIMEOUT: Final = 300
DEFAULT_FAULTHANDLER_TIMEOUT: Final = 30
DEFAULT_LOG_RETENTION: Final = 30


def missing_stages(stages: list[str], *, application: bool = False) -> tuple[str, ...]:
    """Return mandatory stages absent from a proposed validation plan."""
    return tuple(
        stage
        for stage in MANDATORY_STAGES
        if stage not in stages and not (application and stage == "build")
    )


DOCUMENTATION_CHECKS = (
    "forge_ci_engine.check_docstrings",
    "forge_ci.interface_docs",
    "forge_ci.doxygen",
)


_CATEGORIES = {"documentation", "annotations", "formatting", "lint", "naming"}


def effective_severity(config: dict[str, Any], profile: str) -> dict[str, str]:
    """Keep development overrides separate from the read-only release profile."""
    settings = config.get("severity", {})
    quality = config.get("quality", {})
    if (
        not isinstance(settings, dict)
        or settings.keys() - _CATEGORIES
        or any(level not in ("warning", "error") for level in settings.values())
        or not isinstance(quality, dict)
    ):
        raise ValueError("Invalid quality severity configuration")
    formatting = quality.get("formatting", "required")
    if formatting not in ("required", "advisory", "disabled"):
        raise ValueError("Invalid quality.formatting")
    levels = {
        "documentation": "warning",
        "annotations": "warning",
        "formatting": {"required": "error", "advisory": "warning", "disabled": "disabled"}[
            formatting
        ],
        "lint": "warning",
        "naming": "error",
        **settings,
    }
    if profile == "release":
        levels.update(formatting="warning", lint="warning", naming="warning")
    return levels


def warning_codes(levels: dict[str, str]) -> dict[str, int]:
    """Only completed checks with recognized finding codes may warn."""
    codes: dict[str, int] = {}
    if levels["formatting"] == "warning":
        codes.update({"Ruff formatting": 1, "Native formatting": 3, "Git whitespace": 3})
    if levels["lint"] == "warning":
        codes["Ruff advisory lint"] = 1
    if levels["naming"] == "warning":
        codes["C++ naming"] = 3
    return codes


def validate_severity(value: object, parser: argparse.ArgumentParser) -> None:
    """Reject unknown categories and levels before executing checks."""
    try:
        effective_severity({"severity": value}, "full")
    except ValueError:
        parser.error("severity requires known categories set to warning or error")


def severity_options(settings: dict[str, str]) -> list[str]:
    """Use identical defaults for installed validators and native adapters."""
    return [settings.get(key, "warning") for key in ("documentation", "annotations")]


def module_policy(quality: dict[str, Any]) -> tuple[str, int]:
    """Resolve the size check independently of complexity and documentation."""
    limit = quality.get("max_module_lines", DEFAULT_MODULE_LIMIT)
    if type(limit) is not int or limit < 1:
        raise ValueError("max_module_lines must be a positive integer")
    mode = quality.get("module_size", "advisory")
    if "module_review" in quality:
        if type(quality["module_review"]) is not bool or "module_size" in quality:
            raise ValueError("Use either boolean module_review or module_size")
        mode = "advisory" if quality["module_review"] else "required"
    elif "module_size" not in quality and limit != DEFAULT_MODULE_LIMIT:
        # Legacy custom caps were gates. Generated standard limits are advisory.
        mode = "required"
    if mode not in ("required", "advisory", "disabled"):
        raise ValueError("quality.module_size must be advisory, required or disabled")
    return str(mode), limit


def validation_stages(quality: dict[str, Any], *, strict: bool, application: bool) -> list[str]:
    """Resolve and validate the same stages for execution and consumer review."""
    stages = quality.get(
        "stages",
        [stage for stage in MANDATORY_STAGES if not (application and stage == "build")]
        if strict
        else ["check", "types", "test", "docs", "size"],
    )
    if (
        not isinstance(stages, list)
        or not stages
        or any(not isinstance(stage, str) or stage not in MANDATORY_STAGES for stage in stages)
        or len(set(stages)) != len(stages)
    ):
        raise ValueError("Invalid quality stages")
    required = list(stages)
    if module_policy(quality)[0] == "disabled" and "size" not in required:
        required.append("size")
    if strict and missing_stages(required, application=application):
        raise ValueError("Policy requires all mandatory validation stages")
    return stages
