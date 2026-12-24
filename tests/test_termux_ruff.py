"""Regression coverage for the native executable dependency bridge."""

from pathlib import Path

import pytest

from forge_ci.termux_ruff import bridge_metadata, verify_bridge


def test_bridge_is_idempotent(tmp_path: Path) -> None:
    assert bridge_metadata(tmp_path, "0.17.8")
    metadata = tmp_path / "ruff-0.17.8.dist-info"
    original = (metadata / "METADATA").read_bytes()
    assert not bridge_metadata(tmp_path, "0.17.8")
    assert (metadata / "METADATA").read_bytes() == original
    verify_bridge(tmp_path, "0.17.8")


def test_bridge_tracks_native_version_changes(tmp_path: Path) -> None:
    bridge_metadata(tmp_path, "0.17.8")
    assert bridge_metadata(tmp_path, "0.17.9")
    assert not (tmp_path / "ruff-0.17.8.dist-info").exists()
    verify_bridge(tmp_path, "0.17.9")


def test_foreign_ruff_metadata_is_protected(tmp_path: Path) -> None:
    foreign = tmp_path / "ruff-0.17.6.dist-info"
    foreign.mkdir()
    (foreign / "INSTALLER").write_text("pip\n")

    with pytest.raises(ValueError, match="Conflicting pip-managed Ruff"):
        bridge_metadata(tmp_path, "0.17.8")

    assert (foreign / "INSTALLER").read_text() == "pip\n"


def test_bridge_does_not_create_python_executable(tmp_path: Path) -> None:
    bridge_metadata(tmp_path, "0.17.8")
    assert not (tmp_path / "ruff").exists()
    assert not (tmp_path / "ruff.py").exists()
