"""Constrain managed Ruff commands to consumer-owned configured files."""

import os
import subprocess
import sys
from pathlib import Path

from forge_ci_engine.source_scope import resolve_scope


def scoped_commands(
    root: Path, plan: list[list[str]], executable: str
) -> list[list[str]]:
    """Preserve configured discovery and narrow each managed Ruff target."""
    if not any(command[0] == "ruff" for command in plan):
        return plan
    root = root.resolve()
    owned = set(resolve_scope(root).files)
    discovered = subprocess.check_output(
        [executable, "check", "--show-files", "--force-exclude", "."],
        cwd=root,
        text=True,
    )
    files = sorted(
        path
        for name in discovered.splitlines()
        if (path := root / name).is_relative_to(root)
        and path.relative_to(root) in owned
    )
    result: list[list[str]] = []
    for command in plan:
        if command[0] != "ruff":
            result.append(command)
            continue
        if "--" in command:
            raise ValueError("Forwarded Ruff arguments require scope-aware target validation")
        # Managed commands end with one or more existing source directories.
        split = len(command)
        while split > 2:
            target = root / command[split - 1]
            if not target.is_dir() or command[split - 1].startswith("-"):
                break
            split -= 1
        if split == len(command):
            raise ValueError("Managed Ruff command has no recognized source directory")
        targets = [(root / name).resolve() for name in command[split:]]
        if any(not target.is_relative_to(root) for target in targets):
            raise ValueError("Ruff target outside consumer repository")
        selected = [
            str(path) for path in files if any(path.is_relative_to(target) for target in targets)
        ]
        if not selected:
            result.append([sys.executable, "-I", "-c", "print('No owned Ruff inputs')"])
            continue
        prefix = [*command[:split], "--"]
        batch: list[str] = []
        size = sum(len(os.fsencode(arg)) + 1 for arg in prefix)
        for name in selected:
            length = len(os.fsencode(name)) + 1
            if batch and size + length > 32768:
                result.append([*prefix, *batch])
                batch = []
                size = sum(len(os.fsencode(arg)) + 1 for arg in prefix)
            batch.append(name)
            size += length
        result.append([*prefix, *batch])
    return result
