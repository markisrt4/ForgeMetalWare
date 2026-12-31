"""Exercise committed and working-tree whitespace checks."""

import subprocess
from pathlib import Path

from forge_ci.whitespace import check


def git(root: Path, *args: str) -> None:
    """Run a fixture Git command."""
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def test_whitespace(tmp_path: Path) -> None:
    """Detect committed, staged and unstaged whitespace."""
    git(tmp_path, "init")
    git(tmp_path, "config", "user.name", "Fixture")
    git(tmp_path, "config", "user.email", "fixture@example.invalid")
    source = tmp_path / "example.txt"
    source.write_text("clean\n", encoding="utf-8")
    git(tmp_path, "add", "example.txt")
    git(tmp_path, "commit", "-m", "Initial")
    assert check(tmp_path) == 0
    source.write_text("dirty \n", encoding="utf-8")
    assert check(tmp_path) == 1
    assert check(tmp_path, advisory=True) == 3
    git(tmp_path, "add", "example.txt")
    assert check(tmp_path) == 1
    git(tmp_path, "commit", "-m", "Dirty")
    assert check(tmp_path) == 1


def test_unborn_head(tmp_path: Path) -> None:
    """Check staged and unstaged changes before the initial commit."""
    git(tmp_path, "init")
    assert check(tmp_path) == 0
    source = tmp_path / "example.txt"
    source.write_text("clean\n", encoding="utf-8")
    git(tmp_path, "add", "example.txt")
    assert check(tmp_path) == 0
    source.write_text("dirty \n", encoding="utf-8")
    assert check(tmp_path) == 1
    git(tmp_path, "add", "example.txt")
    assert check(tmp_path) == 1
    source.write_text("clean\n", encoding="utf-8")
    git(tmp_path, "add", "example.txt")
    assert check(tmp_path) == 0


def test_conflict_markers_block_advisory_mode(tmp_path: Path) -> None:
    """Conflict markers are integrity failures even alongside trailing spaces."""
    git(tmp_path, "init")
    (tmp_path / "conflict.txt").write_text("<<<<<<< ours\ntext  \n=======\n>>>>>>> theirs\n")
    git(tmp_path, "add", "conflict.txt")
    assert check(tmp_path, advisory=True) == 1
