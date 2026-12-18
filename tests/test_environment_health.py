"""Regression coverage for quality environment fingerprints."""

from pathlib import Path

from forge_ci.environment_health import fingerprint


def test_configuration_drift(tmp_path: Path) -> None:
    """Detect changes to project configuration."""
    original = fingerprint(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'example'\n")
    changed = fingerprint(tmp_path)
    assert changed != original
    assert fingerprint(tmp_path) == changed


def test_constraints_drift(tmp_path: Path) -> None:
    """Include the configured dependency constraints in the fingerprint."""
    (tmp_path / "forge-ci.toml").write_text('[environment]\nconstraints = "constraints.txt"\n')
    constraints = tmp_path / "constraints.txt"
    constraints.write_text("example==1\n")
    original = fingerprint(tmp_path)
    constraints.write_text("example==2\n")
    assert fingerprint(tmp_path) != original
