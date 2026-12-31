"""Check Git whitespace in the current revision and tracked working changes."""

import os
import subprocess
import sys
from pathlib import Path

from forge_ci_engine.source_scope import configured_scope


def _batch(root: Path, command: list[str], paths: list[str], advisory: bool) -> int:
    """Git also reports conflict markers through --check. Keep those blocking."""
    result = subprocess.run(
        ["git", "--literal-pathspecs", *command[1:], "--", *paths],
        cwd=root,
        check=False,
        env=dict(os.environ, LC_ALL="C"),
        capture_output=True,
    )
    if result.stdout:
        print(result.stdout.decode(errors="replace"), end="")
    if result.stderr:
        print(result.stderr.decode(errors="replace"), end="", file=sys.stderr)
    if not result.returncode:
        return 0
    diagnostics = [line for line in result.stdout.splitlines() if not line.startswith(b"+")]
    if (
        advisory
        and result.returncode == 2
        and not result.stderr
        and diagnostics
        and all(
            line.endswith(
                (
                    b": trailing whitespace.",
                    b": space before tab in indent.",
                    b": new blank line at EOF.",
                )
            )
            for line in diagnostics
        )
    ):
        return 3
    return 1


def check(root: Path, *, advisory: bool = False) -> int:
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
        inventory = ["--name-only" if argument == "--check" else argument for argument in command]
        changed = subprocess.check_output([*inventory, "-z"], cwd=root)
        paths = [os.fsdecode(name) for name in changed.split(b"\0") if name]
        batch: list[str] = []
        size = 0
        for name in sorted(set(paths)):
            if Path(name) not in owned:
                continue
            length = len(os.fsencode(name)) + 1
            if batch and size + length > 32768:
                code = _batch(root, command, batch, advisory)
                if code == 1:
                    return 1
                status = status or code
                batch = []
                size = 0
            batch.append(name)
            size += length
        if batch:
            code = _batch(root, command, batch, advisory)
            if code == 1:
                return 1
            status = status or code
    return status


if __name__ == "__main__":
    raise SystemExit(check(Path.cwd(), advisory=sys.argv[1:] == ["--advisory"]))
