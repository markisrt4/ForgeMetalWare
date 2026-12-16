"""Opt-in development selection with full fallback for unknown dependencies."""

import os
import subprocess
from pathlib import Path


def changed_tests(root: Path) -> tuple[list[str], str]:
    """Select modified leaf tests only, never infer source coverage from filenames."""

    def git(*args: str) -> set[bytes]:
        data = subprocess.check_output(
            ["git", *args], cwd=root, stderr=subprocess.DEVNULL
        )
        return set(data.split(b"\0")) - {b""}

    try:
        paths = git("diff", "--name-only", "--no-renames", "-z", "HEAD", "--") | git(
            "ls-files", "--others", "--exclude-standard", "-z"
        )
    except (OSError, subprocess.CalledProcessError):
        return [], "Git change information unavailable"
    if not paths:
        return [], "no working-tree changes"
    selected = []
    for raw in sorted(paths):
        path = Path(os.fsdecode(raw))
        file = root / path
        if (
            not path.match("test_*.py")
            or not {"tests", "unit_test", "integration_test"}.intersection(path.parts)
            or not file.is_file()
            or file.resolve() != file
            or str(path).startswith(("-", "@"))
        ):
            return [], "source, shared inputs, deletion or unknown dependencies"
        selected.append(path.as_posix())
    return selected, "only test modules changed relative to HEAD"
