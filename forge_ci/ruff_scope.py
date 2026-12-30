"""Constrain managed Ruff commands to consumer-owned configured files."""

import os
import subprocess
import sys
from pathlib import Path

from forge_ci_engine.source_scope import configured_scope


def scoped_commands(
    root: Path, plan: list[list[str]], executable: str, *, require_correction: bool = False
) -> list[list[str]]:
    """Preserve configured discovery and narrow each managed Ruff target."""
    if not any(command[0] == "ruff" for command in plan):
        return plan
    root = root.resolve()
    owned = set(configured_scope(root).files)
    discovered = subprocess.check_output(
        [executable, "check", "--show-files", "--force-exclude", "."],
        cwd=root,
        text=True,
    )
    files = sorted(
        path
        for name in discovered.splitlines()
        if (path := root / name).is_relative_to(root) and path.relative_to(root) in owned
    )
    result: list[list[str]] = []
    for command in plan:
        if command[0] != "ruff":
            result.append(command)
            continue
        forwarded = "--" in command
        if forwarded:
            split = command.index("--")
            names = command[split + 1 :]
        else:
            # Managed commands end with one or more existing source directories.
            split = len(command)
            while split > 2:
                target = root / command[split - 1]
                if not target.is_dir() or command[split - 1].startswith("-"):
                    break
                split -= 1
            names = command[split:]
        if not names:
            raise ValueError("Managed Ruff command has no recognized source target")
        targets = []
        for name in names:
            raw = root / name
            target = raw.resolve()
            if (
                not name
                or name.startswith(("-", "@"))
                or ".." in Path(name).parts
                or not target.is_relative_to(root)
                or raw != target
            ):
                raise ValueError(f"Ruff target outside consumer repository or indirect: {name}")
            targets.append(target)
        selected = sorted(
            str(path) for path in files if any(path.is_relative_to(target) for target in targets)
        )
        if forwarded and any(
            not any(Path(name).is_relative_to(target) for name in selected) for target in targets
        ):
            raise ValueError("Forwarded Ruff target has no owned configured inputs")
        if not selected:
            if require_correction and (
                "--fix" in command or (command[1] == "format" and "--check" not in command)
            ):
                raise ValueError("Requested Ruff correction has no owned configured inputs")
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
