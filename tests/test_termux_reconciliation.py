"""Regression coverage for the 0.12.7 Termux qualification findings."""

import sys
from importlib import import_module
from importlib.machinery import ModuleSpec
from pathlib import Path

import pytest

from forge_ci import cli, environment_health, platform, revisions
from forge_core.platform import tool_version
from forge_release import cli as release


@pytest.mark.parametrize("name", ["forge", "forge-ci", "forge-release"])
def test_standalone_version(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Version reporting needs no repository, installation arguments or release action."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FORGE_PLATFORM_VERSION", raising=False)
    monkeypatch.setattr(sys, "argv", [name, "--version"])
    entry = {"forge": platform.main, "forge-ci": cli.main, "forge-release": release.main}
    assert entry[name]() == 0
    assert capsys.readouterr().out.splitlines()[0] == f"{name} {tool_version()}"


@pytest.mark.parametrize("module", ["clipboard", "stage_cache"])
def test_loaded_wrapper_source(
    module: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An imported alias must still verify the installed wrapper, including stale files."""
    name = f"forge_ci.{module}"
    implementation = import_module(name)
    assert implementation.__name__ != name
    checkout = tmp_path / "forge_ci"
    checkout.mkdir()
    source = checkout / f"{module}.py"
    source.write_text("# compatibility wrapper\n")
    parent = ModuleSpec("forge_ci", loader=None, is_package=True)
    parent.submodule_search_locations = [str(checkout)]
    specs = {"forge_ci": parent, name: implementation.__spec__}
    monkeypatch.setattr(environment_health.util, "find_spec", specs.get)
    assert environment_health.checkout_source_drift(tmp_path) == []

    installed = tmp_path / "site-packages" / "forge_ci"
    installed.mkdir(parents=True)
    parent.submodule_search_locations = [str(installed)]
    wrapper = installed / source.name
    wrapper.write_bytes(source.read_bytes())
    assert environment_health.checkout_source_drift(tmp_path) == []
    wrapper.write_text("# stale wrapper\n")
    assert environment_health.checkout_source_drift(tmp_path) == [f"forge_ci/{source.name}"]
    wrapper.unlink()
    assert environment_health.checkout_source_drift(tmp_path) == [f"forge_ci/{source.name}"]


def test_quality_tool_selection(tmp_path: Path) -> None:
    """Only explicit setup requests can use the legacy quality tool selector."""
    policy = tmp_path / "forge-ci.toml"
    policy.write_text('[consumer]\nextras = ["dev"]\n')
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text('[project.optional-dependencies]\ndev = ["example"]\n')
    assert revisions.setup_extras(tmp_path, None) == ("dev",)
    assert revisions.setup_extras(tmp_path, []) == ()
    assert revisions.setup_extras(tmp_path, ["quality"]) == ()
    assert revisions.setup_extras(tmp_path, ["quality", "dev"]) == ("dev",)
    unknown = revisions.setup_extras(tmp_path, ["quality", "typo"])
    with pytest.raises(ValueError, match="Unknown project extra: typo"):
        revisions.declarations(tmp_path, unknown)
    policy.write_text('[consumer]\nextras = ["quality"]\n')
    with pytest.raises(ValueError, match="Unknown project extra: quality"):
        revisions.declarations(tmp_path, revisions.setup_extras(tmp_path, None))
    manifest.write_text(manifest.read_text() + 'quality = ["native-lib"]\n')
    for explicit in (None, ["quality"]):
        selection = revisions.setup_extras(tmp_path, explicit)
        assert selection == ("quality",)
        assert set(revisions.declarations(tmp_path, selection)) == {"native-lib"}
