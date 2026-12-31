"""Exercise stable release candidate version selection."""

import argparse
from pathlib import Path
from types import SimpleNamespace

import pytest

from forge_release.candidate_prepare import (
    git,
    prepare_candidate,
    recover_candidate,
    remote_candidate,
    select_version,
)
from forge_release.evidence import fingerprint
from forge_release.operations import ApprovalRequired


@pytest.mark.parametrize(
    ("bump", "expected"),
    [("patch", "0.12.4"), ("minor", "0.13.0"), ("major", "1.0.0")],
)
def test_select_version(bump: str, expected: str) -> None:
    """Reset lower version components when incrementing."""
    assert select_version("0.12.3", bump, None) == expected


def test_custom_version() -> None:
    """Require a strictly increasing explicit version."""
    assert select_version("0.12.3", None, "0.14.1") == "0.14.1"
    with pytest.raises(ValueError):
        select_version("0.12.3", None, "0.12.3")
    with pytest.raises(ValueError):
        select_version("0.12.3", "patch", "0.14.1")


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """Create an isolated repository without network access."""
    root = tmp_path / "source"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Forge Test")
    git(root, "config", "user.email", "forge@example.invalid")
    (root / "pyproject.toml").write_text('[project]\nversion = "0.12.3"\n')
    git(root, "add", ".")
    git(root, "commit", "-m", "Initial metadata")
    return root


def request() -> argparse.Namespace:
    """Build a standalone candidate request."""
    return argparse.Namespace(
        action="prepare-candidate",
        repository="",
        profile="standalone",
        bump="patch",
        version=None,
        branch="",
        revision="",
        approve=None,
    )


def test_approved_branch_creation(checkout: Path) -> None:
    """Reject unapproved changes and create the branch only after approval."""
    args = request()
    with pytest.raises(ApprovalRequired) as challenge:
        prepare_candidate(args, checkout)
    assert git(checkout, "branch", "--show-current") == "main"
    assert not git(checkout, "status", "--porcelain")
    args.approve = challenge.value.token
    result = prepare_candidate(args, checkout)
    assert result["state"] == "prepared"
    assert result["metadata_digest"] == fingerprint(
        {"pyproject.toml": ['[project]\nversion = "0.12.3"\n', '[project]\nversion = "0.12.4"\n']}
    )
    assert git(checkout, "branch", "--show-current") == "release/0.12.4"
    assert 'version = "0.12.4"' in (checkout / "pyproject.toml").read_text()


def test_remote_tag_conflict(checkout: Path, tmp_path: Path) -> None:
    """Reject an existing remote tag even when it is absent locally."""
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(remote))
    git(checkout, "remote", "add", "origin", str(remote))
    git(checkout, "push", "origin", "HEAD:refs/tags/v0.12.4")
    with pytest.raises(ValueError, match="tag already exists remotely"):
        prepare_candidate(request(), checkout)
    assert not git(checkout, "status", "--porcelain")


def test_dirty_checkout(checkout: Path) -> None:
    """Preserve uncommitted user changes."""
    (checkout / "pyproject.toml").write_text('[project]\nversion = "0.12.5"\n')
    with pytest.raises(ValueError, match="clean working tree"):
        prepare_candidate(request(), checkout)


def test_remote_branch_conflict(checkout: Path, tmp_path: Path) -> None:
    """Reject a remote candidate pointing to a different commit."""
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(remote))
    git(checkout, "remote", "add", "origin", str(remote))
    git(checkout, "push", "origin", "HEAD:refs/heads/release/0.12.4")
    git(checkout, "commit", "--allow-empty", "-m", "Advance source")
    with pytest.raises(ValueError, match="Remote candidate branch differs"):
        prepare_candidate(request(), checkout)
    assert git(checkout, "branch", "--show-current") == "main"
    assert not git(checkout, "status", "--porcelain")


def test_approval_invalidated_by_revision(checkout: Path) -> None:
    """Bind approval to the exact source commit."""
    args = request()
    with pytest.raises(ApprovalRequired) as challenge:
        prepare_candidate(args, checkout)
    args.approve = challenge.value.token
    git(checkout, "commit", "--allow-empty", "-m", "Advance source")
    with pytest.raises(ApprovalRequired):
        prepare_candidate(args, checkout)
    assert git(checkout, "branch", "--show-current") == "main"
    assert not git(checkout, "status", "--porcelain")


def test_metadata_failure_rolls_back(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Restore the original branch and metadata after a failed write."""
    args = request()
    with pytest.raises(ApprovalRequired) as challenge:
        prepare_candidate(args, checkout)
    args.approve = challenge.value.token
    original_write = Path.write_text

    def fail_candidate(path: Path, data: str, encoding: str = "utf-8") -> int:
        if 'version = "0.12.4"' in data:
            raise OSError("Injected write failure")
        return original_write(path, data, encoding=encoding)

    monkeypatch.setattr(Path, "write_text", fail_candidate)
    with pytest.raises(OSError, match="Injected write failure"):
        prepare_candidate(args, checkout)
    assert git(checkout, "branch", "--show-current") == "main"
    assert not git(checkout, "branch", "--list", "release/0.12.4")
    assert not git(checkout, "status", "--porcelain")


def test_shared_manifest_version(checkout: Path) -> None:
    """Prepare version-bound shared metadata with the project version."""
    manifest = checkout / "forge_ci/consumer-manifest.json"
    manifest.parent.mkdir()
    manifest.write_text('{"release": "0.12.3", "files": {}}\n')
    git(checkout, "add", ".")
    git(checkout, "commit", "-m", "Shared metadata")
    args = request()
    with pytest.raises(ApprovalRequired) as challenge:
        prepare_candidate(args, checkout)
    assert "0.12.3" in manifest.read_text()
    args.approve = challenge.value.token
    result = prepare_candidate(args, checkout)
    assert "forge_ci/consumer-manifest.json" in result["metadata"]
    assert '"release": "0.12.4"' in manifest.read_text()


def test_publication_requires_enrolled_remote(checkout: Path) -> None:
    """Do not treat local preparation approval as remote publication authority."""
    args = request()
    with pytest.raises(ApprovalRequired) as challenge:
        prepare_candidate(args, checkout)
    args.approve = challenge.value.token
    with pytest.raises(ValueError, match="requires an enrolled remote repository"):
        prepare_candidate(args, checkout, publish=True)
    assert git(checkout, "branch", "--show-current") == "main"
    assert not git(checkout, "status", "--porcelain")


def test_recovery_without_receipt(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never publish an ordinary local commit without authenticated evidence."""
    monkeypatch.setattr("forge_release.candidate_prepare.latest", lambda *args, **kwargs: {})
    recover_candidate(checkout, "example/project", "0.12.3")
    assert git(checkout, "branch", "--show-current") == "main"
    assert not git(checkout, "status", "--porcelain")


def test_recovery_rejects_changed_checkout(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject an authenticated receipt for a different local revision."""
    receipt = {
        "state": "committed",
        "candidate_revision": "0" * 40,
        "branch": "main",
    }
    monkeypatch.setattr("forge_release.candidate_prepare.latest", lambda *args, **kwargs: receipt)
    with pytest.raises(ValueError, match="requires checkout reconciliation"):
        recover_candidate(checkout, "example/project", "0.12.3")
    assert not git(checkout, "status", "--porcelain")


def test_recovery_reconciles_successful_push(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recognize a published candidate without repeating the push."""
    parent = git(checkout, "rev-parse", "HEAD")
    git(checkout, "switch", "-c", "release/0.12.4")
    git(checkout, "commit", "--allow-empty", "-m", "Candidate")
    candidate = git(checkout, "rev-parse", "HEAD")
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(remote))
    git(checkout, "remote", "add", "origin", str(remote))
    git(checkout, "push", "origin", "HEAD:refs/heads/release/0.12.4")
    receipt = {
        "state": "committed",
        "candidate_revision": candidate,
        "branch": "release/0.12.4",
        "revision": parent,
    }
    monkeypatch.setattr("forge_release.candidate_prepare.latest", lambda *args, **kwargs: receipt)
    observations: list[str] = []

    def capture(kind: str, scope: str, data: dict[str, str]) -> None:
        assert kind == "candidate-publication"
        assert scope == "example/project@0.12.4"
        observations.append(data["state"])

    monkeypatch.setattr("forge_release.candidate_prepare.record", capture)
    recover_candidate(checkout, "example/project", "0.12.4")
    assert observations == ["published"]


def test_recovery_rejects_remote_conflict(checkout: Path, tmp_path: Path) -> None:
    """Reject a candidate branch advanced independently on the remote."""
    parent = git(checkout, "rev-parse", "HEAD")
    git(checkout, "switch", "-c", "release/0.12.4")
    git(checkout, "commit", "--allow-empty", "-m", "Candidate")
    candidate = git(checkout, "rev-parse", "HEAD")
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(remote))
    git(checkout, "remote", "add", "origin", str(remote))
    git(checkout, "commit", "--allow-empty", "-m", "Independent advance")
    advanced = git(checkout, "rev-parse", "HEAD")
    git(checkout, "push", "origin", "HEAD:refs/heads/release/0.12.4")
    git(checkout, "reset", "--hard", candidate)
    with pytest.raises(ValueError, match="Remote candidate branch differs"):
        remote_candidate(checkout, "release/0.12.4", ("v0.12.4",), parent)
    assert git(checkout, "ls-remote", "origin", "refs/heads/release/0.12.4").startswith(advanced)


def test_recovery_retries_unchanged_remote(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retry only the candidate bound to an unchanged remote snapshot."""
    parent = git(checkout, "rev-parse", "HEAD")
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(remote))
    git(checkout, "remote", "add", "origin", str(remote))
    git(checkout, "push", "origin", "HEAD:refs/heads/main")
    git(checkout, "switch", "-c", "release/0.12.4")
    snapshot = remote_candidate(checkout, "release/0.12.4", ("v0.12.4",), parent, "main", "main")
    git(checkout, "commit", "--allow-empty", "-m", "Candidate")
    candidate = git(checkout, "rev-parse", "HEAD")
    receipt = {
        "state": "committed",
        "candidate_revision": candidate,
        "branch": "release/0.12.4",
        "revision": parent,
        "profile": "standalone",
        "policy_fingerprint": "policy",
        "contract_digest": "contract",
        "tag": "v0.12.4",
        "source_branch": "main",
        "target": "main",
        "remote": snapshot,
    }
    context = SimpleNamespace(
        version="0.12.4",
        policy_fingerprint="policy",
        contract_digest="contract",
        contract_source="independent",
        require_enrollment=lambda: None,
        verify_files=lambda root: None,
    )
    monkeypatch.setattr("forge_release.candidate_prepare.latest", lambda *args, **kwargs: receipt)
    monkeypatch.setattr("forge_release.candidate_prepare.resolve", lambda *args: context)
    monkeypatch.setattr("forge_release.candidate_prepare.record", lambda *args: None)
    recover_candidate(checkout, "example/project", "0.12.4")
    ref = "refs/heads/release/0.12.4"
    assert git(checkout, "ls-remote", "--refs", "origin", ref) == f"{candidate}\t{ref}"


@pytest.mark.parametrize("matches", [True, False])
def test_recovery_reconstructs_committed_receipt(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, matches: bool
) -> None:
    """Recover only a commit containing the exact authorized metadata."""
    parent = git(checkout, "rev-parse", "HEAD")
    git(checkout, "switch", "-c", "release/0.12.4")
    metadata = checkout / "pyproject.toml"
    before = metadata.read_text()
    after = before.replace("0.12.3", "0.12.4")
    metadata.write_text(after)
    git(checkout, "commit", "-am", "Candidate")
    candidate = git(checkout, "rev-parse", "HEAD")
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", str(remote))
    git(checkout, "remote", "add", "origin", str(remote))
    git(checkout, "push", "origin", "HEAD:refs/heads/release/0.12.4")
    receipt = {
        "state": "authorized",
        "revision": parent,
        "branch": "release/0.12.4",
        "metadata": ["pyproject.toml"],
        "metadata_changes": {
            "pyproject.toml": {"before": before, "after": after if matches else before}
        },
    }
    monkeypatch.setattr("forge_release.candidate_prepare.latest", lambda *args, **kwargs: receipt)
    observations: list[str] = []

    def capture(kind: str, scope: str, data: dict[str, str]) -> None:
        assert kind == "candidate-publication"
        assert scope == "example/project@0.12.4"
        assert data["candidate_revision"] == candidate
        observations.append(data["state"])

    monkeypatch.setattr("forge_release.candidate_prepare.record", capture)
    if matches:
        recover_candidate(checkout, "example/project", "0.12.4")
        assert observations == ["committed", "published"]
    else:
        with pytest.raises(ValueError, match="metadata differs from approval"):
            recover_candidate(checkout, "example/project", "0.12.4")
        assert not observations


@pytest.mark.parametrize("drift", ["none", "dirty", "target"])
def test_approved_merge(checkout: Path, tmp_path: Path, drift: str) -> None:
    """Only an exact approval can publish both parents and advance the checkout."""
    from unittest.mock import Mock

    from forge_release.ancestry import reconcile

    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", str(remote))
    git(checkout, "remote", "add", "origin", str(remote))
    git(checkout, "switch", "-c", "candidate")
    git(checkout, "commit", "--allow-empty", "-m", "candidate")
    local = git(checkout, "rev-parse", "HEAD")
    git(checkout, "switch", "main")
    (checkout / "change").write_text("target")
    git(checkout, "add", "change")
    git(checkout, "commit", "-m", "target")
    base = git(checkout, "rev-parse", "HEAD")
    git(checkout, "push", "origin", "main", "candidate")
    git(checkout, "switch", "candidate")
    context = Mock(
        source="candidate",
        revision=local,
        contract={"target": "main"},
        contract_digest="contract",
        repository="example/project",
        policy_fingerprint="policy",
    )
    args = request()
    with pytest.raises(ApprovalRequired) as challenge:
        reconcile(checkout, args, context)
    assert git(checkout, "rev-parse", "HEAD") == local
    args.approve = challenge.value.token
    if drift == "dirty":
        (checkout / "external").write_text("preserve")
        with pytest.raises(ValueError, match="clean checkout"):
            reconcile(checkout, args, context)
        assert (checkout / "external").read_text() == "preserve"
        assert git(remote, "rev-parse", "candidate") == local
        return
    if drift == "target":
        git(checkout, "switch", "main")
        git(checkout, "commit", "--allow-empty", "-m", "concurrent target change")
        git(checkout, "push", "origin", "main")
        git(checkout, "switch", "candidate")
        with pytest.raises(ApprovalRequired) as changed:
            reconcile(checkout, args, context)
        assert changed.value.token != args.approve
        assert git(remote, "rev-parse", "candidate") == local
        return
    with pytest.raises(ValueError, match="fresh release plan"):
        reconcile(checkout, args, context)
    assert git(checkout, "show", "-s", "--format=%P") == f"{local} {base}"
    assert git(remote, "rev-parse", "candidate") == git(checkout, "rev-parse", "HEAD")


def test_writer_interruption(checkout: Path) -> None:
    """Concurrent maintenance defers and an interrupted release leaves no stale lock."""
    from forge_core.repository_lock import repository_writer

    with pytest.raises(KeyboardInterrupt), repository_writer(checkout) as acquired:
        assert acquired
        with repository_writer(checkout) as concurrent:
            assert not concurrent
        raise KeyboardInterrupt
    with repository_writer(checkout) as recovered:
        assert recovered


def test_content_identity(checkout: Path) -> None:
    """Empty commits retain tree identity while tracked edits change it."""
    from forge_release.evidence import commit_tree

    original = commit_tree(checkout, git(checkout, "rev-parse", "HEAD"))
    git(checkout, "commit", "--allow-empty", "-m", "new revision")
    assert commit_tree(checkout, git(checkout, "rev-parse", "HEAD")) == original
    (checkout / "new").write_text("content")
    git(checkout, "add", "new")
    git(checkout, "commit", "-m", "new tree")
    assert commit_tree(checkout, git(checkout, "rev-parse", "HEAD")) != original
    with pytest.raises(ValueError):
        commit_tree(checkout, "HEAD")


def test_nested_release_writer(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second session or standalone preparation cannot enter an active writer."""
    from unittest.mock import Mock

    from forge_core.repository_lock import repository_writer
    from forge_release import console, session

    monkeypatch.chdir(checkout)
    execute = Mock()
    with repository_writer(checkout) as acquired:
        assert acquired
        with pytest.raises(ValueError, match="Release deferred"):
            session.run_session(console.options(["release"]), execute)
        for action in ("prepare-release", "prepare-candidate"):
            with pytest.raises(ValueError, match="deferred"):
                console.execute(console.options([action]))
    execute.assert_not_called()
