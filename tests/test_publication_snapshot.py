"""Exercise existing-change publication snapshots using real Git repositories."""

from pathlib import Path

import pytest

from forge_ci.publish import existing_snapshot, git, snapshot


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """Create an isolated Git repository."""
    git(tmp_path, "init")
    git(tmp_path, "config", "user.name", "Forge Test")
    git(tmp_path, "config", "user.email", "forge@example.invalid")
    (tmp_path / "tracked.py").write_text("value = 1\n")
    (tmp_path / ".gitignore").write_text("ignored/\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "Initial commit")
    return tmp_path


@pytest.mark.parametrize("staged", [False, True])
def test_new_file(repository: Path, staged: bool) -> None:
    """Capture new files without modifying the real index."""
    (repository / "new.py").write_text("value = 2\n")
    if staged:
        git(repository, "add", "new.py")
    before = git(repository, "write-tree")
    _, diff = existing_snapshot(repository)
    assert b"new.py" in diff
    assert b"+value = 2" in diff
    assert git(repository, "write-tree") == before


def test_partial_staging(repository: Path) -> None:
    """Capture final working tree content while preserving staging."""
    path = repository / "tracked.py"
    path.write_text("value = 2\n")
    git(repository, "add", "tracked.py")
    path.write_text("value = 3\n")
    before = git(repository, "write-tree")
    _, diff = existing_snapshot(repository)
    assert b"+value = 3" in diff
    assert git(repository, "write-tree") == before


def test_deletion(repository: Path) -> None:
    """Capture tracked deletions."""
    (repository / "tracked.py").unlink()
    _, diff = existing_snapshot(repository)
    assert b"deleted file mode" in diff


def test_rename(repository: Path) -> None:
    """Capture both sides of a rename."""
    git(repository, "mv", "tracked.py", "renamed.py")
    _, diff = existing_snapshot(repository)
    assert b"tracked.py" in diff
    assert b"renamed.py" in diff


def test_ignored(repository: Path) -> None:
    """Exclude ignored artifacts."""
    directory = repository / "ignored"
    directory.mkdir()
    (directory / "artifact.bin").write_bytes(b"generated")
    _, diff = existing_snapshot(repository)
    assert not diff


def test_changed_contents(repository: Path) -> None:
    """Detect changes to newly added files."""
    path = repository / "new.py"
    path.write_text("value = 1\n")
    before = existing_snapshot(repository)
    path.write_text("value = 2\n")
    assert existing_snapshot(repository) != before


def test_correction_policy(repository: Path) -> None:
    """Preserve restrictive correction-only behavior."""
    (repository / "new.py").write_text("value = 2\n")
    with pytest.raises(ValueError, match="Only unstaged"):
        snapshot(repository)
