"""Summarize independent quality stages without losing failure diagnostics."""

from __future__ import annotations

from forge_ci.policy import DOCUMENTATION_CHECKS, DOCUMENTATION_WARNING
from forge_core.diagnostics import command_summary


def prerequisite(command: list[str], action: str) -> bool:
    """Identify environment setup commands that block dependent execution."""
    return action in {"setup", "setup-tools"} or any(
        module in command
        for module in (
            "forge_ci.verify_tools",
            "forge_ci.dependencies",
            "forge_ci.revisions",
            "forge_ci.environment_health",
        )
    )


MANDATORY_RUFF_RULES = "E9,F821,F822,F823"


def stage_outcome(command: list[str], result: int) -> str:
    """Treat lint findings as advisory only when a mandatory pass follows."""
    if result == DOCUMENTATION_WARNING and any(item in command for item in DOCUMENTATION_CHECKS):
        return "WARN"
    if result == 0:
        return "PASS"
    if (
        result == 1
        and command[:2] == ["ruff", "check"]
        and ("--fix" in command or "--select" not in command)
    ):
        return "WARN"
    return "FAIL"


def stage_name(command: list[str]) -> str:
    """Return a readable stage label for an existing command."""
    if command[:2] == ["ruff", "check"]:
        if "--fix" in command:
            return "Ruff corrections"
        return "Ruff mandatory lint" if "--select" in command else "Ruff advisory lint"
    if command[:2] == ["ruff", "format"]:
        return "Ruff formatting" if "--check" in command else "Ruff format corrections"
    labels = {
        "mypy": "mypy",
        "pytest": "pytest",
        "build": "Package build",
        "forge_ci.pip_maintenance": "Quality pip",
        "forge_ci.verify_tools": "Tool preflight",
        "forge_ci.dependencies": "Environment preflight",
        "forge_ci.revisions": "Dependency revisions",
        "forge_ci.environment_health": "Environment fingerprint",
        "forge_ci_engine.check_docstrings": "Doxygen contracts",
        "forge_ci.interface_docs": "Interface contracts",
        "forge_ci_engine.check_markdown_links": "Markdown links",
        "forge_ci_engine.check_mermaid_legends": "Mermaid diagrams",
        "forge_ci.module_size": "Module size",
        "forge_ci.doxygen": "Doxygen generation",
        "forge_ci.whitespace": "Git whitespace",
    }
    if "-m" in command:
        index = command.index("-m") + 1
        if index < len(command):
            return labels.get(command[index], command[index])
    return command_summary("+ " + " ".join(command)).removeprefix("+ ")


def validation_summary(results: list[tuple[str, str, float, int | None]], status: int) -> str:
    """Render stage outcomes and the aggregate exit status."""
    lines = ["Forge CI Validation Summary", "=" * 40]
    for name, outcome, elapsed, code in results:
        detail = "not executed" if code is None else f"exit {code}"
        lines.append(f"{outcome:4}  {name} ({elapsed:.2f}s; {detail})")
    lines.append("=" * 40)
    for label, outcome in (
        ("Passed", "PASS"),
        ("Warnings", "WARN"),
        ("Failed", "FAIL"),
        ("Skipped", "SKIP"),
    ):
        lines.append(f"{label}: {sum(row[1] == outcome for row in results)}")
    if pending := sum(row[1] == "NOT EVALUATED" for row in results):
        lines.append(f"Not evaluated: {pending}")
    if cached := sum(row[1] == "CACHED PASS" for row in results):
        lines.append(f"Cached passes: {cached}")
    cancelled = sum(row[1] == "CANCELLED" for row in results)
    if cancelled:
        lines.append(f"Cancelled: {cancelled}")
    overall = "CANCELLED" if status == 130 else "FAILED" if status else "PASSED"
    if not status and any(row[1] == "WARN" for row in results):
        overall = "PASSED WITH WARNINGS"
    lines.extend([f"Overall result: {overall}", f"Exit code: {status}"])
    return "\n".join(lines)
