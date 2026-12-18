"""Test safe and repeatable registry proposal generation."""

from pathlib import Path

import pytest

from forge_ci.onboarding_enrollment import enroll
from forge_ci.registry import repository_entry


def test_enrollment(tmp_path: Path) -> None:
    """Preserve the live registry and generate a disabled enrollment."""
    registry = tmp_path / "repositories.toml"
    original = "schema_version = 1\n[repositories]\n"
    registry.write_text(original, encoding="utf-8")
    assert enroll(registry, "example/library", "main", "src/library", "interfaces")
    assert registry.read_text(encoding="utf-8") == original
    proposal = registry.with_name("repositories.toml.onboarding")
    assert repository_entry(proposal, "library")["enabled"] is False
    assert not enroll(registry, "example/library", "main", "src/library", "interfaces")
    with pytest.raises(ValueError, match="differs"):
        enroll(registry, "example/library", "main", "src/other", "interfaces")


def test_proposal_symlink(tmp_path: Path) -> None:
    """Reject a proposal redirected outside the registry."""
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    proposal = registry.with_name("repositories.toml.onboarding")
    proposal.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="symlink"):
        enroll(registry, "example/library", "main", "src/library", "interfaces")


def test_native_enrollment(tmp_path: Path) -> None:
    """Keep native enrollment disabled until reviewed."""
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    assert enroll(registry, "example/native", "main", "src", "interfaces", language="cpp")
    entry = repository_entry(registry.with_name("repositories.toml.onboarding"), "native")
    assert entry["adapter"] == "native"
    assert entry["enabled"] is False


def test_native_authorization(tmp_path: Path) -> None:
    """Require explicit native enrollment rather than a repository name list."""
    from forge_ci.registry import permits_native_validation

    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    assert not permits_native_validation(registry, "native")
    assert enroll(registry, "example/native", "main", "src", "interfaces", language="mixed")
    proposal = registry.with_name("repositories.toml.onboarding")
    assert permits_native_validation(proposal, "native")
    assert not permits_native_validation(proposal, "unknown")


def test_empty_quality_extras(tmp_path: Path) -> None:
    """Preserve an explicit empty extras list in the trusted registry."""
    from forge_ci.registry import quality_extras

    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    assert enroll(registry, "example/library", "main", "library", "docstrings", quality_extras=[])
    proposal = registry.with_name("repositories.toml.onboarding")
    assert quality_extras(proposal, "library") == ""


def test_branch_enrollment_proposal_excludes_release_sync(tmp_path: Path) -> None:
    """Keep an explicit development branch eligible for reviewed validation only."""
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    assert enroll(
        registry,
        "example/library",
        "feature/ci-onboarding",
        "src/library",
        "docstrings",
        language="mixed",
        quality_extras=["dev"],
        validation_only=True,
    )
    entry = repository_entry(registry.with_name("repositories.toml.onboarding"), "library")
    assert entry["branches"] == ["feature/ci-onboarding"]
    assert entry["enabled"] is False
    assert entry["agent_dispatch"] is False
    assert entry["native_validation"] is True
    assert "release" not in entry
