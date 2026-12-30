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


def test_checkout_version_repair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Repair only mismatched self-checkout metadata without dependency upgrades."""
    from forge_ci import provision

    manifest = tmp_path / "pyproject.toml"
    manifest.write_text('[project]\nname = "forge-ci"\nversion = "0.12.6"\n')
    monkeypatch.setattr(provision.sys, "prefix", str(tmp_path / "venv"))
    monkeypatch.setattr(provision.metadata, "version", lambda name: "0.12.5")
    assert provision.checkout_version_repair(tmp_path) == [
        provision.sys.executable,
        "-m",
        "pip",
        "install",
        "--no-deps",
        "-e",
        ".",
    ]
    monkeypatch.setattr(provision.metadata, "version", lambda name: "0.12.6")
    assert provision.checkout_version_repair(tmp_path) == []
    manifest.write_text('[project]\nname = "consumer"\nversion = "1.0"\n')
    assert provision.checkout_version_repair(tmp_path) == []


def test_checkout_mismatch_live_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep version mismatch and repair instructions in the live failure excerpt."""
    from forge_ci import environment_health
    from forge_core.live_progress import LiveProgress

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "forge-ci"\nversion = "0.12.6"\n')
    monkeypatch.setattr(environment_health.metadata, "version", lambda name: "0.12.5")
    assert environment_health.verify_checkout_version(tmp_path) == 1
    progress = LiveProgress(None, True)
    progress.capture_activity(capsys.readouterr().out.encode())
    assert "Expected 0.12.6, installed 0.12.5" in progress.error_excerpt
    assert "pip install --no-deps -e ." in progress.error_excerpt


@pytest.mark.parametrize(
    ("language", "action"),
    [("c", "setup-tools"), ("cpp", "setup-tools"), ("mixed", "setup"), ("python", "setup")],
)
def test_baseline_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    language: str,
    action: str,
) -> None:
    import sys

    from forge_ci import environment
    from forge_ci import environment_health as health

    monkeypatch.chdir(tmp_path)
    (tmp_path / "forge-ci.toml").write_text(f'schema_version=1\nlanguage="{language}"\n')
    receipt = tmp_path / "receipt"
    monkeypatch.setattr(sys, "argv", ["health", "--require-baseline"])
    monkeypatch.setattr(health, "host_readiness", lambda: 0)
    monkeypatch.setattr(health, "verify_checkout_version", lambda root: 0)
    monkeypatch.setattr(health, "tool_versions", dict)
    monkeypatch.setattr(health, "provisioned_extras", lambda root: None)
    monkeypatch.setattr(health, "baseline_path", lambda root, prefix: receipt)
    monkeypatch.setattr(health, "fingerprint", lambda root, tools: "current")
    for reason in ("No provisioning baseline", "Environment drift"):
        assert health.main() == 1
        output = capsys.readouterr().out
        assert reason in output and f"forge-ci {action}" in output
        if action == "setup-tools":
            assert "forge-ci setup " not in output
        receipt.write_text("old\n")
    monkeypatch.setattr(environment.subprocess, "call", lambda *args, **kwargs: 1)
    with pytest.raises(ValueError, match=f"forge-ci {action} or"):
        environment.require_baseline(tmp_path, tmp_path / "venv/bin/python")
