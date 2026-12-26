"""Opt-in development selection with full fallback for unknown dependencies."""

import ast
import os
import subprocess
from pathlib import Path

from forge_ci_engine.source_scope import configured_scope


def changed_tests(root: Path) -> tuple[list[str], str]:
    """Select modified leaf tests only, never infer source coverage from filenames."""

    def git(*args: str) -> set[bytes]:
        data = subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL)
        return set(data.split(b"\0")) - {b""}

    try:
        paths = git("diff", "--name-only", "--no-renames", "-z", "HEAD", "--") | git(
            "ls-files", "--others", "--exclude-standard", "-z"
        )
    except (OSError, subprocess.CalledProcessError):
        return [], "Git change information unavailable"
    try:
        owned = set(configured_scope(root).files)
    except (OSError, ValueError, subprocess.CalledProcessError):
        return [], "source ownership unavailable"
    if not paths:
        return [], "no working-tree changes"
    selected = []
    for raw in sorted(paths):
        path = Path(os.fsdecode(raw))
        file = root / path
        if (
            path not in owned
            or not path.match("test_*.py")
            or not {"tests", "unit_test", "integration_test"}.intersection(path.parts)
            or not file.is_file()
            or file.resolve() != file
            or str(path).startswith(("-", "@"))
        ):
            return [], "source, shared inputs, deletion or unknown dependencies"
        selected.append(path.as_posix())
    try:
        modules = {Path(item).stem for item in selected}
        for relative in sorted(owned):
            if relative.suffix != ".py":
                continue
            if not (
                {"tests", "integration_test", "unit_test"}.intersection(relative.parts)
                or relative.name == "conftest.py"
            ):
                continue
            source = root / relative
            if source.resolve() != source or not source.is_file():
                return [], "test dependency unavailable"
            tree = ast.parse(source.read_bytes())
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names_used = [alias.name for alias in node.names]
                    if isinstance(node, ast.ImportFrom) and node.module:
                        names_used.append(node.module)
                    if any(modules.intersection(name.split(".")) for name in names_used):
                        return [], "changed test imported by another module"
                if isinstance(node, ast.Name) and node.id in {
                    "pytest_plugins",
                    "__import__",
                    "import_module",
                }:
                    return [], "dynamic test loading or plugins"
                if isinstance(node, ast.Attribute) and node.attr in {
                    "import_module",
                    "spec_from_file_location",
                }:
                    return [], "dynamic imports"
                if relative.as_posix() in selected and (
                    (isinstance(node, ast.Name) and node.id in {"fixture", "pytestmark"})
                    or (isinstance(node, ast.Attribute) and node.attr == "fixture")
                    or (
                        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and node.name.startswith("pytest_")
                    )
                ):
                    return [], "changed fixtures, hooks or groups"
    except (OSError, ValueError, SyntaxError, RecursionError, subprocess.CalledProcessError):
        return [], "test dependency information incomplete"
    return selected, "only leaf test modules changed relative to HEAD"
