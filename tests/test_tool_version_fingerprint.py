"""Ensure native tool changes invalidate cached validation inputs."""

from pathlib import Path

from forge_ci_engine.environment import fingerprint


def test_native_ruff_drift_changes_fingerprint(tmp_path: Path) -> None:
    first = fingerprint(tmp_path, tools={"ruff": "ruff 0.17.6"})
    assert first == fingerprint(tmp_path, tools={"ruff": "ruff 0.17.6"})
    assert first != fingerprint(tmp_path, tools={"ruff": "ruff 0.17.8"})
