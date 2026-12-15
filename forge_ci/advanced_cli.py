"""Run advanced Ruff diagnostics and report reviewable correction candidates."""

import argparse
import subprocess
from pathlib import Path

from forge_ci.advanced_diagnostics import parse_diagnostics
from forge_ci.advanced_plan import plan


def main() -> int:
    """Inspect configured Ruff violations without modifying source files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--rule", action="append", default=[])
    args = parser.parse_args()
    root = args.repo.resolve()
    command = ["ruff", "check", "--no-fix", "--no-fix-only", "--output-format", "json"]
    if args.rule:
        command.extend(["--select", ",".join(args.rule)])
    command.append(".")
    try:
        result = subprocess.run(
            command, cwd=root, capture_output=True, text=True, check=False
        )
        if result.returncode not in (0, 1):
            print(result.stderr)
            return 2
        candidates = plan(root, parse_diagnostics(result.stdout))
    except (OSError, ValueError, TypeError):
        print("Unable to generate advanced correction plan.")
        return 2
    for candidate in candidates:
        diagnostic = candidate.diagnostic
        disposition = candidate.disposition
        if candidate.edit is not None:
            disposition += " (replacement available)"
        print(
            f"{diagnostic.filename}:{diagnostic.row}:{diagnostic.column}: "
            f"{diagnostic.code} {disposition}"
        )
    print(f"Advanced review: {len(candidates)} violations; no files modified.")
    return int(bool(candidates))


if __name__ == "__main__":
    raise SystemExit(main())
