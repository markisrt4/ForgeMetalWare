"""Check Git whitespace in the current revision and tracked working changes."""

import os
import subprocess
from pathlib import Path

from forge_ci_engine.source_scope import configured_scope


def check(root: Path) -> int:
    """Check committed, staged and unstaged changes without modifying the tree."""
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
        cwd=root,
        check=False,
        capture_output=True,
    )
    commands = [
        ["git", "diff", "--cached", "--check"],
        ["git", "diff", "--check"],
    ]
    if head.returncode == 0:
        commands.insert(0, ["git", "show", "--format=", "--check", "HEAD"])
    owned = set(configured_scope(root).files)
    status = 0
    for command in commands:
        inventory = [
            "--name-only" if argument == "--check" else argument for argument in command
        ]
        changed = subprocess.check_output([*inventory, "-z"], cwd=root)
        paths = [os.fsdecode(name) for name in changed.split(b"\0") if name]
        batch: list[str] = []
        size = 0
        for name in sorted(set(paths)):
            if Path(name) not in owned:
                continue
            length = len(os.fsencode(name)) + 1
            if batch and size + length > 32768:
                if subprocess.run(
                    ["git", "--literal-pathspecs", *command[1:], "--", *batch],
                    cwd=root,
                    check=False,
                ).returncode:
                    status = 1
                batch = []
                size = 0
            batch.append(name)
            size += length
        if batch and subprocess.run(
            ["git", "--literal-pathspecs", *command[1:], "--", *batch],
            cwd=root,
            check=False,
        ).returncode:
            status = 1
    return status


if __name__ == "__main__":
    raise SystemExit(check(Path.cwd()))
