"""Discover supported action families and prerequisites without running tools."""

import argparse
import importlib.util
import json
import shutil
import sys
import tomllib
from pathlib import Path

from forge_ci.policy import MANDATORY_STAGES

PROFILES = ("quick", "smart", "full", "release")
COMPLETE = ("full", "release")
QUALITY_ACTIONS = (
    "check",
    "format",
    "fix",
    "types",
    "types-report",
    "types-fix",
    "test",
    "build",
    "validate",
    "static",
    "quality",
    "docs",
    "docs-build",
    "setup",
    "init",
    "size",
    "architecture",
    "cpp-naming",
    "setup-tools",
    "sync-tools",
    "create-env",
    "doctor",
)
NATIVE = {
    "check",
    "format",
    "fix",
    "doctor",
    "docs",
    "docs-build",
    "build",
    "types",
    "test",
    "validate",
    "cpp-naming",
}
STAGES = frozenset(MANDATORY_STAGES)
REPORTS = ("size", "architecture", "responsibility")
SPECIAL = (
    "capabilities",
    "governance",
    "consumer",
    "consumer-setup",
    "metrics",
    "repositories",
    "onboard",
    "dependencies",
    "report",
    "open-pr",
    "pr",
    "watch-ci",
    "ci-logs",
    "responsibility",
)


def language(root: Path) -> str:
    """Prefer the repository declaration, falling back to project markers."""
    config = root / "forge-ci.toml"
    if config.is_file():
        result = tomllib.loads(config.read_text()).get("language", "python")
        if result not in ("python", "mixed", "cpp", "c"):
            raise ValueError("Unsupported language")
        return str(result)
    if (root / "CMakeLists.txt").is_file():
        return "mixed" if (root / "pyproject.toml").exists() else "cpp"
    return "python"


def inventory(kind: str) -> dict[str, str]:
    """Describe adapter coverage, leaving project-specific checks to doctor."""
    result = {}
    for action in (*QUALITY_ACTIONS, *SPECIAL):
        status = "supported"
        if action == "governance" and not all(shutil.which(t) for t in ("gitleaks", "trivy")):
            status = "missing_prerequisites"
        elif action == "cpp-naming" and kind != "cpp":
            status = "inapplicable"
        elif action in REPORTS:
            status = "partial"
            if (
                action != "architecture"
                and kind != "python"
                and any(
                    importlib.util.find_spec(name) is None
                    for name in (
                        "tree_sitter",
                        "tree_sitter_c" if kind == "c" else "tree_sitter_cpp",
                    )
                )
            ):
                status = "missing_prerequisites"
        elif (
            kind in {"cpp", "c"}
            and action in QUALITY_ACTIONS
            and action not in NATIVE | {"quality", "static", "init", "sync-tools", "create-env"}
        ):
            status = "unimplemented"
        elif (
            kind != "python"
            and action in {"build", "types", "test", "validate", "quality", "static", "fix"}
            and not shutil.which("cmake")
        ):
            status = "missing_prerequisites"
        elif (
            kind == "mixed"
            and action in QUALITY_ACTIONS
            and action not in NATIVE | {"quality", "static"}
        ):
            status = "partial"
        elif kind in {"cpp", "c"} and action in {"metrics", "dependencies"}:
            status = "partial"
        elif action in {"open-pr", "pr", "watch-ci", "ci-logs"} and not shutil.which("gh"):
            status = "missing_prerequisites"
        result[action] = status
    return result


def dispatch(root: Path, action: str, args: list[str]) -> int | None:
    """Keep unqualified Python gates on their original execution path."""
    if action == "governance":
        from forge_ci import governance

        return governance.run(root, args)
    if action in {"consumer", "consumer-setup"}:
        from forge_ci import consumer

        return consumer.setup(root) if action == "consumer-setup" else consumer.main(root, args)
    if action == "metrics":
        from forge_ci import metrics

        return metrics.main(root, args)
    if action in {"repositories", "onboard"}:
        from forge_ci import onboarding

        return onboarding.main([action, *args], root=root)
    if action == "dependencies":
        from forge_ci import revisions

        return revisions.main(args, root=root)
    if action == "report":
        from forge_ci import run_report

        return run_report.main(args)
    if action in {"open-pr", "pr", "watch-ci", "ci-logs"}:
        from forge_ci import github_tools

        return github_tools.main(["--repo", str(root), action, *args])
    if action == "capabilities":
        parser = argparse.ArgumentParser(prog="forge-ci capabilities")
        output = parser.add_mutually_exclusive_group()
        output.add_argument("--json", action="store_true")
        output.add_argument(
            "--markdown",
            action="store_true",
            help="Generate the action reference for this checkout",
        )
        options = parser.parse_args(args)
        kind = language(root)
        actions = inventory(kind)
        if options.markdown:
            print(f"# Forge CI actions for {kind}\n\n| Command | Availability |\n|---|---|")
            for name, state in actions.items():
                print(f"| `forge-ci {name}` | {state} |")
        elif options.json:
            print(json.dumps(dict(language=kind, profiles=PROFILES, actions=actions)))
        elif sys.stdout.isatty():
            from rich.console import Console
            from rich.table import Table

            table = Table("Action", "Availability", title=f"Forge CI · {kind}")
            for name, state in actions.items():
                table.add_row(name, state.replace("_", " "))
            Console().print(table)
        else:
            print("\n".join(f"{name:20} {state}" for name, state in actions.items()))
        return 0
    if action in REPORTS and (
        action == "responsibility"
        or any(
            a.split("=")[0]
            in {
                "--analysis",
                "--clipboard",
                "--json",
                "--help",
                "-h",
                "--format",
                "--level",
                "--forbid",
                "--build-dir",
                "--baseline",
                "--enforce",
            }
            or a.startswith("--max-")
            for a in args
        )
        or language(root) != "python"
    ):
        from forge_ci.analysis_cli import run

        return run(root, action, args)
    return None
