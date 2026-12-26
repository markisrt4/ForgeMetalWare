"""Run advanced Ruff diagnostics and report reviewable correction candidates."""

import argparse
import subprocess
from pathlib import Path

from forge_ci.advanced_apply import apply_safe
from forge_ci.advanced_diagnostics import Diagnostic, parse_diagnostics
from forge_ci.advanced_plan import Candidate, plan
from forge_ci.environment import ruff_executable
from forge_ci.ruff_scope import scoped_commands


def format_report(candidates: list[Candidate], label: str) -> str:
    """Format unresolved diagnostics for terminal and clipboard review."""
    report: list[str] = []
    for candidate in candidates:
        diagnostic = candidate.diagnostic
        disposition = candidate.disposition
        if candidate.edit is not None:
            disposition += " (replacement available)"
        report.append(
            f"{diagnostic.filename}:{diagnostic.row}:{diagnostic.column}: "
            f"{diagnostic.code} {disposition}"
        )
    report.append(f"{label}: {len(candidates)} violations; no files modified during review.")
    return "\n".join(report)


def main(argv: list[str] | None = None) -> int:
    """Inspect Ruff violations and optionally apply conservative corrections."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--rule", action="append", default=[])
    parser.add_argument("--fix", action="store_true")
    args = parser.parse_args(argv)
    root = args.repo.resolve()
    command = ["ruff", "check", "--no-fix", "--no-fix-only", "--output-format", "json"]
    if args.rule:
        command.extend(["--select", ",".join(args.rule)])
    command.append(".")
    def inspect() -> list[Diagnostic]:
        diagnostics = []
        executable = ruff_executable()
        for selected in scoped_commands(root, [command], executable):
            if selected[0] != "ruff":
                continue
            result = subprocess.run(
                [executable, *selected[1:]], cwd=root, capture_output=True, text=True, check=False
            )
            if result.returncode not in (0, 1):
                raise ValueError(result.stderr)
            diagnostics.extend(parse_diagnostics(result.stdout))
        return diagnostics

    try:
        diagnostics = inspect()
        if args.fix:
            changed = apply_safe(root, diagnostics)
            print(f"Advanced corrections applied: {changed}")
            if changed:
                diagnostics = inspect()
            remaining = plan(root, diagnostics)
            report = format_report(remaining, "Advanced verification")
            print(report)
            if remaining:
                from forge_ci.clipboard import copy

                copy(report.encode("utf-8"))
            return 0
        candidates = plan(root, diagnostics)
    except (OSError, ValueError, TypeError, SyntaxError, subprocess.CalledProcessError) as exc:
        print(f"Unable to generate advanced correction plan: {exc}")
        return 2
    output = format_report(candidates, "Advanced review")
    print(output)
    if candidates:
        from forge_ci.clipboard import copy

        copy(output.encode("utf-8"))
    return int(bool(candidates))


if __name__ == "__main__":
    raise SystemExit(main())
