"""Run the fast quality checks for the files changed in a pull request."""

import argparse
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from forge_ci.environment import ruff_executable
from forge_ci.interface_docs import documentation_errors as interface_errors
from forge_ci_engine.check_docstrings import documentation_errors
from forge_ci_engine.check_markdown_links import inspect_links
from forge_ci_engine.check_mermaid_legends import missing_legends
from forge_ci_engine.source_scope import configured_scope


def changed_paths(root: Path, base: str | None, *, before: str | None = None) -> list[Path]:
    """Return changed paths, including deletions and both sides of renames."""
    revision = before or base
    if revision:
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise ValueError("Expected the Git comparison commit SHA")
        separator = ".." if before else "..."
        command = [
            "diff",
            "--no-renames",
            "--name-only",
            "-z",
            f"{revision}{separator}HEAD",
            "--",
        ]
    else:
        command = [
            "show",
            "--format=",
            "--diff-merges=first-parent",
            "--no-renames",
            "--name-only",
            "-z",
            "HEAD",
            "--",
        ]
    output = subprocess.check_output(["git", *command], cwd=root)
    return sorted({root / os.fsdecode(name) for name in output.split(b"\0") if name})


def _run(root: Path, command: list[str]) -> bool:
    return subprocess.run(command, cwd=root, check=False).returncode == 0


def _docs_errors(root: Path, paths: list[Path]) -> list[str]:
    with (root / "forge-ci.toml").open("rb") as stream:
        config = tomllib.load(stream)
    settings = config.get("documentation", {})
    quality = config.get("quality", {})
    python_paths = [path for path in paths if path.suffix == ".py"]
    markdown_paths = [path for path in paths if path.suffix == ".md"]
    failures = []
    docs_root = config.get("doxygen_root")
    if settings.get("doxygen_docstrings") and docs_root is None:
        docs_root = quality.get("module_root")
        if docs_root is None:
            raise ValueError("Doxygen docstrings require quality.module_root")
    if docs_root is not None:
        source = (root / docs_root).resolve()
        if not source.is_relative_to(root) or not source.is_dir():
            raise ValueError("Doxygen root must be a directory in the repository")
        failures.extend(
            documentation_errors(
                source,
                paths=[path for path in python_paths if path.is_relative_to(source)],
            )
        )
    if settings.get("interface_contracts"):
        interfaces = [path for path in python_paths if path.name.endswith("_if.py")]
        failures.extend(interface_errors(root, paths=interfaces)[0])
    if settings.get("markdown_links"):
        failures.extend(inspect_links(root, paths=markdown_paths)[0])
    if settings.get("mermaid_legends"):
        legend = settings.get("mermaid_legend_class")
        if not isinstance(legend, str) or not legend:
            raise ValueError("Mermaid legends require mermaid_legend_class")
        failures.extend(
            f"{path}: missing Mermaid diagram legend ({legend})"
            for path in missing_legends(root, legend, paths=markdown_paths)
        )
    return failures


def main() -> int:
    """Run enabled checks only for changed files in the checkout."""
    parser = argparse.ArgumentParser(description=__doc__)
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--base")
    comparison.add_argument("--before")
    parser.add_argument("--ruff", action="store_true")
    parser.add_argument("--docs", action="store_true")
    parser.add_argument("--docs-inventory", action="store_true")
    args = parser.parse_args()
    root = Path.cwd().resolve()
    changed = changed_paths(root, args.base, before=args.before)
    owned = set(configured_scope(root).files)
    files = [path for path in changed if path.relative_to(root) in owned]
    print(f"Fast quality checks scoped to {len(files)} changed files", flush=True)
    succeeded = True
    lint_paths = [
        str(path.relative_to(root)) for path in files if path.suffix in {".py", ".pyi", ".ipynb"}
    ]
    if args.ruff and lint_paths:
        ruff = ruff_executable()
        lint = _run(
            root,
            [
                ruff,
                "check",
                "--force-exclude",
                "--no-fix",
                "--no-fix-only",
                "--line-length",
                "100",
                "--extend-select",
                "E4,E7,E9,F,B,I",
                "--",
                *lint_paths,
            ],
        )
        formatted = _run(
            root,
            [
                ruff,
                "format",
                "--check",
                "--force-exclude",
                "--line-length",
                "100",
                "--",
                *lint_paths,
            ],
        )
        succeeded = lint and formatted
    if args.docs:
        failures = _docs_errors(root, files)
        for failure in failures:
            print(failure, file=sys.stderr)
        succeeded = not failures and succeeded
    # The inventory is a generated file whose inputs include deleted or renamed docs.
    if args.docs_inventory and any(
        path.suffix == ".md" or path == root / "ci/docs_inventory.py" for path in changed
    ):
        inventory = _run(root, [sys.executable, "ci/docs_inventory.py", "--check"])
        succeeded = inventory and succeeded
    return 0 if succeeded else 1
