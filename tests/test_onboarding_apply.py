"""Test non-destructive local consumer provisioning."""

from pathlib import Path

import pytest

from forge_ci import onboarding_apply


def test_apply_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Create files once and refuse divergent existing configuration."""
    monkeypatch.setattr(onboarding_apply, "repository", lambda root: "example/library")
    monkeypatch.setattr(
        onboarding_apply,
        "capture",
        lambda root, *args: str(tmp_path) if args[-1] == "--show-toplevel" else "revision",
    )
    files = {"forge-ci.toml": "schema_version = 1\n"}
    assert onboarding_apply.apply_files(tmp_path, "example/library", "revision", files)
    assert not onboarding_apply.apply_files(tmp_path, "example/library", "revision", files)
    with pytest.raises(ValueError, match="differs"):
        onboarding_apply.apply_files(
            tmp_path, "example/library", "revision", {"forge-ci.toml": "different"}
        )


def test_native_doxyfile_is_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Native onboarding can install a Doxyfile without replacing user files."""
    monkeypatch.setattr(onboarding_apply, "repository", lambda root: "example/native")
    monkeypatch.setattr(
        onboarding_apply,
        "capture",
        lambda root, *args: str(tmp_path) if args[-1] == "--show-toplevel" else "revision",
    )
    files = {"Doxyfile": "PROJECT_NAME = Consumer\n"}
    assert onboarding_apply.apply_files(tmp_path, "example/native", "revision", files)
    assert (tmp_path / "Doxyfile").read_text(encoding="utf-8") == files["Doxyfile"]
