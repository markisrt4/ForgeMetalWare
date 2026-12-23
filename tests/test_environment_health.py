"""Regression coverage for quality environment fingerprints."""

from pathlib import Path

import pytest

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


def test_same_version_source_drift(tmp_path: Path) -> None:
    """Detect stale installed source even without a version change."""
    from forge_ci.environment_health import checkout_source_drift

    package = tmp_path / "forge_ci"
    package.mkdir()
    (package / "cli.py").write_text("# stale source\n")
    assert checkout_source_drift(tmp_path) == ["forge_ci/cli.py"]


def test_editable_namespace_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve editable packages without a module origin."""
    from importlib.machinery import ModuleSpec

    from forge_ci import environment_health

    package = tmp_path / "forge_ci"
    package.mkdir()
    (package / "cli.py").write_text("# matching source\n")
    (package / "__init__.py").write_text('"""Package documentation."""\n')
    parent = ModuleSpec("forge_ci", loader=None, is_package=True)
    parent.submodule_search_locations = [str(tmp_path / "site-packages" / "forge_ci")]
    child = ModuleSpec("forge_ci.cli", loader=None, origin=str(package / "cli.py"))
    specs = {"forge_ci": parent, "forge_ci.cli": child}
    monkeypatch.setattr(environment_health.util, "find_spec", specs.get)
    assert environment_health.checkout_source_drift(tmp_path) == []
    (package / "__init__.py").write_text("VALUE = 1\n")
    assert environment_health.checkout_source_drift(tmp_path) == ["forge_ci/__init__.py"]
