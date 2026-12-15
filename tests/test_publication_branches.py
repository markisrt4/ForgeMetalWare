"""Regression tests for publication branch ancestry and remote changes."""

import subprocess
from pathlib import Path

import pytest

from forge_ci.publish import Publication, record_corrections, resumable


def git(root: Path, *args: str) -> None:
    """Run a Git fixture command."""
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repositories(tmp_path: Path) -> tuple[Path, Path]:
    """Create a bare remote and two independent working copies."""
    git(tmp_path, "init", "--bare", "--initial-branch=main", "remote.git")
    git(tmp_path, "clone", "remote.git", "local")
    local = tmp_path / "local"
    git(local, "config", "user.name", "Synthetic Tester")
    git(local, "config", "user.email", "tester@example.invalid")
    commit(local, "initial")
    git(local, "push", "-u", "origin", "main")
    git(tmp_path, "clone", "remote.git", "other")
    other = tmp_path / "other"
    git(other, "config", "user.name", "Synthetic Tester")
    git(other, "config", "user.email", "tester@example.invalid")
    return local, other


def commit(root: Path, value: str) -> None:
    """Commit a synthetic tracked file."""
    (root / "sample.txt").write_text(value, encoding="utf-8")
    git(root, "add", "sample.txt")
    git(root, "commit", "-m", value)


def test_ahead_without_corrections(repositories: tuple[Path, Path]) -> None:
    """Publish already committed changes even without new corrections."""
    local, other = repositories
    commit(local, "ahead")
    publication = Publication(local)
    publication.capture()
    assert publication.finish() == 0
    git(other, "pull", "--ff-only")
    assert (other / "sample.txt").read_text(encoding="utf-8") == "ahead"


@pytest.mark.parametrize("diverged", [False, True])
def test_reject_non_fast_forward(
    repositories: tuple[Path, Path], diverged: bool
) -> None:
    """Reject behind and diverged branches."""
    local, other = repositories
    if diverged:
        commit(local, "local")
    commit(other, "remote")
    git(other, "push")
    with pytest.raises(ValueError, match="behind or diverged"):
        Publication(local)


def test_remote_changes_during_validation(repositories: tuple[Path, Path]) -> None:
    """Reject a remote update after capturing the validation snapshot."""
    local, other = repositories
    publication = Publication(local)
    publication.capture()
    commit(other, "remote")
    git(other, "push")
    with pytest.raises(ValueError, match="Upstream changed"):
        publication.finish()


def test_resume_recorded_corrections(repositories: tuple[Path, Path]) -> None:
    local, other = repositories
    (local / "sample.txt").write_text("corrected", encoding="utf-8")
    record_corrections(local)
    assert resumable(local)
    publication = Publication(local)
    publication.capture()
    assert publication.finish() == 0
    git(other, "pull", "--ff-only")
    assert (other / "sample.txt").read_text(encoding="utf-8") == "corrected"
    assert not resumable(local)


def test_modified_receipt_rejected(repositories: tuple[Path, Path]) -> None:
    local, _ = repositories
    path = local / "sample.txt"
    path.write_text("corrected", encoding="utf-8")
    record_corrections(local)
    path.write_text("manual edit", encoding="utf-8")
    assert not resumable(local)
    with pytest.raises(ValueError, match="clean working tree"):
        Publication(local)


def test_failed_validation_can_resume(repositories: tuple[Path, Path]) -> None:
    local, _ = repositories
    publication = Publication(local)
    (local / "sample.txt").write_text("corrected", encoding="utf-8")
    publication.capture()
    assert resumable(local)
    retry = Publication(local)
    retry.capture()
    assert retry.finish() == 0


def test_untracked_changes_invalidate_receipt(repositories: tuple[Path, Path]) -> None:
    local, _ = repositories
    (local / "sample.txt").write_text("corrected", encoding="utf-8")
    record_corrections(local)
    (local / "unrelated.txt").write_text("manual", encoding="utf-8")
    assert not resumable(local)
