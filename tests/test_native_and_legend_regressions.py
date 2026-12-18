"""Regression coverage for shared native and documentation checks."""

from pathlib import Path
from unittest.mock import Mock

from forge_ci import dependencies
from forge_ci_engine.check_mermaid_legends import has_legend


def test_pillow_native_import_and_ownership(monkeypatch):
    prefix = Path("/data/data/com.termux/files/usr")
    filename = prefix / "lib/python/site-packages/PIL/__init__.py"
    monkeypatch.setattr(dependencies.sys, "platform", "android")
    monkeypatch.setattr(dependencies.sys, "base_prefix", str(prefix))
    monkeypatch.setattr(dependencies.platform, "machine", lambda: "aarch64")
    abi = f"cp{dependencies.sys.version_info.major}{dependencies.sys.version_info.minor}"
    dist = Mock(version="13.0.0")
    dist.read_text.return_value = f"Tag: {abi}-{abi}-android_aarch64"
    monkeypatch.setattr(dependencies.metadata, "distribution", Mock(return_value=dist))
    importer = Mock(return_value=Mock(__file__=str(filename)))
    monkeypatch.setattr(dependencies.importlib, "import_module", importer)
    monkeypatch.setattr(Path, "resolve", lambda self: self)
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    owner = Mock(return_value=f"python-pillow: {filename}")
    monkeypatch.setattr(dependencies.subprocess, "check_output", owner)
    assert dependencies.native_compatible("pillow", "13.0.0")
    importer.assert_called_once_with("PIL")
    owner.return_value = f"unrelated: {filename}"
    assert not dependencies.native_compatible("pillow", "13.0.0")
    assert not dependencies.native_compatible("pillow", "12.0.0")


def test_mermaid_legend_class_tokens():
    name = "forge-diagram-legend"
    assert has_legend('<div class="forge-diagram-legend orc-diagram-legend"></div>', name)
    assert has_legend("<div class='orc-diagram-legend forge-diagram-legend'></div>", name)
    assert not has_legend('<div class="forge-diagram-legend-extra"></div>', name)
    assert not has_legend('<div data-class="forge-diagram-legend"></div>', name)
