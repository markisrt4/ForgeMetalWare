"""Regression contracts for distribution, classification and component ownership."""

import ast
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from forge_ci import release
from forge_ci.source_policy import category
from forge_design.__main__ import build
from forge_release import cli


def test_release_imports():
    assert release.main is cli.main
    assert release.verify_candidate is cli.verify_candidate


def test_core_dependency_direction():
    root = Path(__file__).resolve().parents[1]
    for name in ("resources.py", "ssh.py"):
        tree = ast.parse((root / "forge_core" / name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(("forge_ci", "forge_release"))
            if isinstance(node, ast.Import):
                assert not any(
                    item.name.startswith(("forge_ci", "forge_release")) for item in node.names
                )


def test_design_manifest(tmp_path):
    first = build(tmp_path / "first")
    assert first.read_bytes() == build(tmp_path / "second").read_bytes()
    with ZipFile(first) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["schema"] == 1
        assert set(manifest["sha256"]) == set(archive.namelist()) - {"manifest.json"}
        for name, digest in manifest["sha256"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == digest


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("vendor/a.py", "vendored"),
        ("src/third_party/b.h", "vendored"),
        ("tests/test_x.py", "tests"),
        ("ci/gate.py", "infrastructure"),
        ("generated/x.js", "generated"),
        ("src/a.py", "production"),
        ("dist/b.py", "build"),
        ("src/binary.bin", "unclassified"),
    ],
)
def test_classification(path, expected):
    assert category(Path(path)) == expected


def test_selection_falls_back_on_shared_inputs(tmp_path, monkeypatch):
    from forge_ci_engine.selection import changed_tests

    files = [b"tests/test_example.py"]
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_example.py").touch()
    monkeypatch.setattr("subprocess.check_output", lambda *args, **kwargs: b"\0".join(files))
    assert changed_tests(tmp_path)[0] == ["tests/test_example.py"]
    files.append(b"tests/conftest.py")
    assert not changed_tests(tmp_path)[0]


def test_inventory_reasons(tmp_path):
    from forge_ci.metrics import measure
    from forge_ci.source_policy import source_name

    assert category(Path("Containerfile")) == "infrastructure"
    assert category(Path("app.service")) == "configuration"
    assert category(Path("LICENSE")) == "documentation"
    assert category(Path("icons/helper.svg")) == "asset"
    assert category(Path("vendor/LICENSE")) == "vendored"
    assert source_name(Path("run"), b"#!/usr/bin/env bash\n") == "run.sh"
    assert measure(tmp_path, {}, {})["reason"] == "not a Git checkout"
    assert measure(tmp_path / "missing", {}, {})["reason"] == "checkout absent"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/music/py.typed", "configuration"),
        ("deploy/Kbuild", "infrastructure"),
        ("simulation/Containerfile.android", "infrastructure"),
        ("ui/mainwindow.ui", "configuration"),
        ("app/debug.keystore.b64", "signing-material"),
        ("runit/app/down", "configuration"),
        ("fixtures/device-tree-model", "data"),
        ("LUCIDE-LICENSE", "documentation"),
        ("airplay.sqlite3", "runtime"),
        ("cad/part.scad", "cad"),
    ],
)
def test_termux_inventory_categories(path, expected):
    assert category(Path(path)) == expected


def test_termux_launcher_without_shebang():
    assert (
        category(Path("infrastructure/deployment/termux/service/run"), b"set -eu\n")
        == "infrastructure"
    )


def test_inventory_aliases(tmp_path, monkeypatch):
    from forge_ci import metrics

    (tmp_path / ".git").mkdir()
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "alias.json").symlink_to("config.json")
    (tmp_path / "missing.json").symlink_to("absent.json")

    def listing(root, *args):
        return b"config.json\0alias.json\0missing.json\0" if args[0] == "ls-files" else b"fixture"

    monkeypatch.setattr(metrics, "git", listing)
    monkeypatch.setattr(metrics, "import_module", lambda name: None)
    result = metrics.measure(tmp_path, {}, {})
    assert result["aliases"] == {"alias.json": "config.json"}
    assert result["omitted"] == ["missing.json"]


def test_changed_test_dependency_fallback(tmp_path, monkeypatch):
    from forge_ci_engine.selection import changed_tests

    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_a(): pass")
    importer = tests / "test_b.py"
    importer.write_text("from .test_a import test_a")

    def listing(args, **kwargs):
        return b"tests/test_a.py\0tests/test_b.py" if "--cached" in args else b"tests/test_a.py"

    monkeypatch.setattr("subprocess.check_output", listing)
    assert not changed_tests(tmp_path)[0]
    importer.write_text("def test_b(): pass")
    assert changed_tests(tmp_path)[0] == ["tests/test_a.py"]
    importer.write_text("pytest_plugins=['test_a']")
    assert not changed_tests(tmp_path)[0]
