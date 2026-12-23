"""Shared Python quality policy and tool version requirements."""

import argparse
import re
from typing import Final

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
DOCUMENTATION_WARNING = 3


def validate_severity(value: object, parser: argparse.ArgumentParser) -> None:
    """Reject unknown categories and levels before executing checks."""
    if (
        not isinstance(value, dict)
        or value.keys() - {"documentation", "annotations"}
        or any(level not in ("warning", "error") for level in value.values())
    ):
        parser.error("severity requires documentation or annotations set to warning or error")


def severity_options(settings: dict[str, str]) -> list[str]:
    """Use identical defaults for installed validators and native adapters."""
    return [settings.get(key, "warning") for key in ("documentation", "annotations")]


def documentation_status(findings: list[str], levels: list[str]) -> int:
    """Reserve a distinct exit code for completed checks with advisory findings."""
    for finding in findings:
        if re.search(r"(^|: )error:", finding, re.I):
            return 1
        message = finding.rsplit(": ", 1)[-1]
        annotation = re.search(r"@|\\param|parameter|argument|return|annotation", message, re.I)
        if levels[int(bool(annotation))] == "error":
            return 1
    return DOCUMENTATION_WARNING if findings else 0
