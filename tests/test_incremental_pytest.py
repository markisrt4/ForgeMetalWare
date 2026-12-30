"""Exercise the real plugin against isolated consumer checkouts."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from quality_helpers import qualified_command

from forge_ci_engine.incremental import MANIFEST, PytestRun, available
from forge_ci_engine.stage_cache import StageCache, digest


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "pyproject.toml").touch()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    for key in (
        "CI",
        "GITHUB_ACTIONS",
        "PYTEST_ADDOPTS",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
        "FORGE_TESTMON_PLAN",
        "TESTMON_DATAFILE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (root / ".gitignore").write_text("__pycache__/\n*.so\n")
    (root / "forge-ci.toml").write_text(
        'schema_version=1\nlanguage="python"\n[quality]\nstages=["test"]\n[testing]\nparallel=true\nalways_run=["*::test_external"]\n[diagnostics]\nclipboard_on_failure=false\n'
    )
    for name in ("one", "two"):
        (root / f"{name}.py").write_text("def value(): return 1\n")
        (root / f"test_{name}.py").write_text(
            f"import {name}\ndef test_value(): assert {name}.value() > 0\n"
        )
    return root


def run(root: Path, *args: str, expected: int = 0) -> str:
    result = subprocess.run(
        qualified_command(root, "validate", "--plain", *args),
        cwd=root,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert result.returncode == expected, result.stdout
    return result.stdout


@pytest.mark.skipif(not available(), reason="install the incremental extra")
def test_selection(repo: Path) -> None:
    args = ("--profile", "quick", "--serial")
    assert "evidence=saved" in run(repo, *args)
    assert "executed=0 reused=2" in run(repo, *args)
    (repo / "one.py").write_text("def value(): return 111\n")
    assert "executed=1 reused=1" in run(repo, *args)
    (repo / "test_two.py").write_text("def test_value(): assert False\n")
    assert "failed=1" in run(repo, *args, expected=1)
    assert "executed=2 reused=0" in run(repo, *args, expected=1)


@pytest.mark.skipif(not available(), reason="install the incremental extra")
def test_parallel_always_and_reset(repo: Path) -> None:
    pytest.importorskip("xdist")
    args = ("--workers", "2")

    def check_pair(total: int, always: int, skipped: int) -> None:
        first = run(repo, *args)
        second = run(repo, *args)
        assert "evidence=saved" in first
        allocations = [
            re.findall(r"Pytest: profile=.*? allocated=([12]) ", output)
            for output in (first, second)
        ]
        assert all(len(values) == 1 for values in allocations)
        # A thermal transition requires fresh execution under the new command.
        executed = always if allocations[0] == allocations[1] else total
        expected = f"executed={executed} reused={total - executed} failed=0 skipped={skipped}"
        assert expected in second, second

    check_pair(2, 0, 0)
    (repo / "test_more.py").write_text(
        "import pytest\n@pytest.mark.forge_always\ndef test_live(): pass\ndef test_external(): pass\n@pytest.mark.skip\ndef test_optional(): pass\n"
    )
    check_pair(5, 3, 1)
    run(repo, "--cache", "clear")
    assert "executed=5 reused=0" in run(repo, *args)


@pytest.mark.skipif(not available(), reason="install the incremental extra")
def test_invalidation(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = ("--serial",)
    assert "evidence=saved" in run(repo, *args)
    for name in ("conftest.py", "native.so", "settings.ini", "unknown.py"):
        (repo / name).write_text("# updated\n")
        assert "executed=2 reused=0" in run(repo, *args)
    (repo / "unknown.py").write_text("x = 1\n")
    assert "unknown source dependencies" in run(repo, *args)
    monkeypatch.setenv("APPLICATION_SETTING", "1")
    assert "executed=2 reused=0" in run(repo, *args)
    assert "executed=2 reused=0" in run(repo, *args, "--no-cache-results")


def test_interrupted_run_withdraws_evidence(repo: Path, tmp_path: Path) -> None:
    cache = StageCache(repo, dict(os.environ))
    cache.directory.mkdir(parents=True)
    manifest = cache.directory / MANIFEST
    record = {"count": 2, "context": "expired"}
    manifest.write_text(json.dumps(dict(record, seal=digest(record))))
    command = [sys.executable, "-m", "pytest"]
    stage = PytestRun(cache, tmp_path / "events", command, 0)
    stage.prepare(command, {}, True, [])
    assert not manifest.exists()
    assert stage.previous == 2
    # Even a subprocess that exits zero without session completion is incomplete.
    stage.events.write_text('["start", "test_a"]\n')
    stage.plan.with_suffix(".local.selection").write_text('{"collected":["test_a"],"reused":[]}')
    assert "not saved" in stage.finish(True, 0)
    assert not manifest.exists()


def test_full_profile(repo: Path) -> None:
    for _ in range(2):
        assert "executed=2 reused=0" in run(repo, "--serial", "--profile", "full")


def test_release_still_requires_policy(repo: Path) -> None:
    assert "requires mandatory policy" in run(repo, "--profile", "release", expected=2)


def test_no_plugin_autoload(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    assert "executed=2 reused=0" in run(repo, "--serial")


def test_dependency_and_abi_context(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = StageCache(repo, {})
    monkeypatch.setattr("forge_ci_engine.stage_cache.editable_inputs", lambda root: {})
    monkeypatch.setattr("forge_ci_engine.stage_cache.fingerprint", lambda root: "revision1")
    initial = cache.key(["pytest"], 0, entries={})
    monkeypatch.setattr("forge_ci_engine.stage_cache.fingerprint", lambda root: "revision2")
    updated = cache.key(["pytest"], 0, entries={})
    assert initial and updated and initial != updated
    monkeypatch.setattr(
        "forge_ci_engine.stage_cache.sysconfig.get_config_var", lambda key: "other_abi"
    )
    assert cache.key(["pytest"], 0, entries={}) != updated
