"""Verify external repository privacy profile isolation."""

from pathlib import Path

import pytest

from forge_audit.profiles import repository_policy


def test_repository_profiles(tmp_path: Path) -> None:
    """Each repository receives its explicitly selected policy."""
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "alpha.toml").write_text('[privacy]\nfail_on = "medium"\n', encoding="utf-8")
    (profiles / "beta.toml").write_text('[privacy]\nfail_on = "critical"\n', encoding="utf-8")
    assert repository_policy(profiles, tmp_path / "alpha").fail_on == "medium"
    assert repository_policy(profiles, tmp_path / "beta").fail_on == "critical"
    with pytest.raises(ValueError):
        repository_policy(profiles, tmp_path / "missing")


def test_checkout_profile_rejected(tmp_path: Path) -> None:
    """Untrusted checkout content cannot supply its own profile directory."""
    root = tmp_path / "alpha"
    profiles = root / "profiles"
    profiles.mkdir(parents=True)
    with pytest.raises(ValueError):
        repository_policy(profiles, root)


def test_symlink_profile_rejected(tmp_path: Path) -> None:
    """Reject profile files redirected through symbolic links."""
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    target = tmp_path / "policy.toml"
    target.write_text("[privacy]\n", encoding="utf-8")
    (profiles / "alpha.toml").symlink_to(target)
    with pytest.raises(ValueError):
        repository_policy(profiles, tmp_path / "alpha")
