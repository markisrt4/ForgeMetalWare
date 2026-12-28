"""Exercise onboarding and qualification without invoking project installers."""

import json
import sys
import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_ci import consumer_policy, environment_health, revisions
from forge_ci.environment import baseline_path
from forge_ci_engine.environment import fingerprint


def test_single_script_plan(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Preview the same metadata that will be committed for a script."""
    (tmp_path / "main.py").touch()
    consumer_policy.initialize(tmp_path, dry_run=True)
    output = capsys.readouterr().out
    assert "profile = application (detected)" in output
    assert "create pyproject.toml" in output
    assert not (tmp_path / "pyproject.toml").exists()
    consumer_policy.initialize(tmp_path)
    manifest = (tmp_path / "pyproject.toml").read_text()
    assert manifest in output
    settings = tomllib.loads(manifest)
    assert "build-system" not in settings
    assert settings["tool"]["mypy"] == {"strict": True, "files": ["."]}
    assert settings["tool"]["ruff"]["line-length"] == 100
    consumer_policy.initialize(tmp_path, update=True)
    assert (tmp_path / "pyproject.toml").read_text() == manifest


def test_package_ownership(tmp_path: Path) -> None:
    """Exclude generated files, nested checkouts and independent subsystems."""
    for name in (
        "src/demo/__init__.py",
        ".venv-quality/a.cpp",
        "build/CMakeLists.txt",
        "foreign/CMakeLists.txt",
        "vendor/CMakeLists.txt",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (tmp_path / "foreign/.git").mkdir()
    (tmp_path / "forge-ci.toml").write_text('[scope]\nsubsystems = ["vendor"]\n')
    consumer_policy.initialize(tmp_path, update=True)
    policy = tomllib.loads((tmp_path / "forge-ci.toml").read_text())
    assert policy["language"] == "python"
    assert policy["profile"] == "library"
    assert policy["quality"]["module_root"] == "src"
    assert policy["scope"]["subsystems"] == ["vendor"]
    assert not (tmp_path / "Doxyfile").exists()


def test_manifest_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo auxiliary writes if the final config write fails."""
    (tmp_path / "main.py").touch()
    create = consumer_policy._create_exclusive

    def fail_config(path: Path, content: str) -> None:
        if path.name == "forge-ci.toml":
            raise OSError("disk full")
        create(path, content)

    monkeypatch.setattr(consumer_policy, "_create_exclusive", fail_config)
    with pytest.raises(OSError, match="disk full"):
        consumer_policy.initialize(tmp_path)
    assert not (tmp_path / "pyproject.toml").exists()


def test_selection_precedence(tmp_path: Path) -> None:
    """Use explicit options as replacements for configured extras."""
    (tmp_path / "forge-ci.toml").write_text('[consumer]\nextras = ["api", "dev"]\n')
    (tmp_path / "pyproject.toml").write_text(
        '[project.optional-dependencies]\napi = ["httpx"]\ndev = ["pytest"]\n'
    )
    assert revisions.selected_extras(tmp_path) == ("api", "dev")
    assert revisions.selected_extras(tmp_path, []) == ()
    selection = revisions.selected_extras(tmp_path, ["dev", "dev"])
    assert set(revisions.declarations(tmp_path, selection)) == {"pytest"}
    with pytest.raises(ValueError, match="unknown"):
        revisions.declarations(tmp_path, ("unknown",))


def test_receipt_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never promote tool setup or missing selected distributions to project success."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(environment_health, "in_host_runtime", lambda: False)
    monkeypatch.setattr(environment_health, "host_readiness", lambda: 0)
    monkeypatch.setattr(environment_health, "tool_versions", dict)
    monkeypatch.setattr(environment_health.metadata, "distributions", list)
    (tmp_path / "forge-ci.toml").write_text('[consumer]\nextras = ["api"]\n')
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text('[project.optional-dependencies]\napi = ["service>=2"]\n')
    verify = ["environment_health", "--require-baseline"]
    record = ["environment_health", "--record"]
    monkeypatch.setattr(sys, "argv", record)
    assert environment_health.main() == 0
    monkeypatch.setattr(sys, "argv", verify)
    assert environment_health.main() == 1
    monkeypatch.setattr(sys, "argv", [*record, "--project"])
    inspect = Mock(return_value=revisions.Status("service", ">=2"))
    monkeypatch.setattr(revisions, "inspect", inspect)
    assert environment_health.main() == 1
    inspect.return_value.result = "matching"
    assert environment_health.main() == 0
    assert environment_health.provisioned_extras(tmp_path) == ("api",)
    monkeypatch.setattr(sys, "argv", verify)
    assert environment_health.main() == 0
    inspect.return_value.result = "missing"
    assert environment_health.main() == 1
    inspect.return_value.result = "matching"
    receipt = baseline_path(tmp_path, tmp_path)
    original = receipt.read_text()
    receipt.write_text(original.splitlines()[0] + "\n" + json.dumps([]) + "\n")
    assert environment_health.main() == 1
    receipt.write_text(original)
    manifest.write_text(manifest.read_text().replace(">=2", ">=3"))
    assert environment_health.main() == 1


def test_nested_requirements(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Invalidate qualification when included constraint files change."""
    monkeypatch.setattr(environment_health.metadata, "distributions", list)
    (tmp_path / "forge-ci.toml").write_text(
        '[consumer.provision]\nrequirements = ["-r", "dev.in"]\n'
    )
    (tmp_path / "dev.in").write_text("-c nested.txt\n")
    nested = tmp_path / "nested.txt"
    nested.write_text("demo==1")
    before = fingerprint(tmp_path, tools={}, selection=())
    assert before != fingerprint(tmp_path, tools={}, selection=("dev",))
    nested.write_text("demo==2")
    assert before != fingerprint(tmp_path, tools={}, selection=())
