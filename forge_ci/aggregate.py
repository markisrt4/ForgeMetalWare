"""Summarize independent quality stages without losing failure diagnostics."""

from __future__ import annotations

from typing import Any

from forge_ci.policy import DOCUMENTATION_CHECKS, DOCUMENTATION_WARNING
from forge_core.diagnostics import command_summary, outcome_detail
from forge_core.lifecycle import describe_exit, operation_lines, stage_progress
from forge_core.quality_policy import MANDATORY_RUFF_RULES as MANDATORY_RUFF_RULES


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


def mandatory_ruff(targets: list[str]) -> list[str]:
    """Run correctness checks independently of consumer lint configuration."""
    return ["ruff", "check", "--isolated", "--no-fix", "--select", MANDATORY_RUFF_RULES, *targets]


def stage_outcome(
    command: list[str], result: int, *, warnings: dict[str, int] | None = None
) -> str:
    """Treat lint findings as advisory only when a mandatory pass follows."""
    if result == DOCUMENTATION_WARNING and any(item in command for item in DOCUMENTATION_CHECKS):
        return "WARN"
    if result == 0:
        return "PASS"
    if warnings is not None and "--fix" not in command:
        if (
            command[:2] in (["ruff", "check"], ["ruff", "format"])
            or "forge_ci.whitespace" in command
        ):
            if warnings.get(stage_name(command)) == result:
                return "WARN"
        return "FAIL"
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


def diagnostic_ranges(
    results: list[tuple[str, str, float, int | None]], labeled: list[tuple[str, int, int]]
) -> list[tuple[str, int, int]]:
    """Reserve the report budget for failures before advisory findings."""
    failures = {name for name, state, _, _ in results if state in {"FAIL", "CANCELLED"}}
    return [entry for entry in labeled if entry[0] in failures] or labeled


def validation_summary(
    results: list[tuple[str, str, float, int | None]],
    status: int,
    *,
    fix_only: bool = False,
    candidate: bool = False,
    elapsed: float | None = None,
    observations: list[dict[str, Any]] | None = None,
) -> str:
    """Render stage outcomes and the aggregate exit status."""
    title = "Forge CI Correction Summary" if fix_only else "Forge CI Validation Summary"
    lines = [title, "=" * 40]
    for name, outcome, seconds, code in results:
        detail = "not executed" if code is None else f"exit {code}"
        lines.append(f"{outcome:4}  {name} ({seconds:.2f}s; {detail})")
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
    outcomes = [row[1] for row in results]
    overall = describe_exit(status, outcomes)
    progress = stage_progress(outcomes)
    if progress["total"]:
        lines.append(f"Stages completed: {progress['completed']}/{progress['total']}")
    if elapsed is not None:
        lines.append(f"Total elapsed: {elapsed:.2f}s")
    lines.extend(operation_lines(observations or []))
    corrections = [row for row in results if row[0].endswith("corrections")]
    if corrections:
        completed = all(row[1] in {"PASS", "WARN"} for row in corrections)
        changes = "candidate prepared" if candidate else "retained"
        lines.append(f"Corrections: {changes}" if completed else "Corrections: incomplete")
        qualification = "skipped" if fix_only else "failed" if status else "passed"
        lines.append(f"Qualification: {qualification}")
    lines.append(outcome_detail(overall))
    lines.extend([f"Overall result: {overall.state}", f"Exit code: {status}"])
    return "\n".join(lines)
