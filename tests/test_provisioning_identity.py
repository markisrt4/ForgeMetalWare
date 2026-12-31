"""Keep provisioning receipts distinct from execution and release evidence."""

import json
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_ci import environment_health as health
from forge_ci.consumer_policy import provisioning_inputs
from forge_ci_engine import environment, stage_cache
from forge_core.qualification import baseline_path
from forge_release import evidence

PYTHON = 'schema_version = 1\nlanguage = "python"\n'


@pytest.fixture
def policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(environment.metadata, "distributions", list)
    monkeypatch.setattr(environment, "tool_versions", dict)
    monkeypatch.setattr(health, "tool_versions", dict)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="demo"\nversion="1"\n[project.optional-dependencies]\na=[]\nb=[]\n'
    )
    path = tmp_path / "forge-ci.toml"
    path.write_text(PYTHON)
    return path


def test_equivalent_policy_and_execution_changes(policy: Path) -> None:
    root = policy.parent
    policy.write_text(PYTHON + '[consumer]\nextras=["b", "a"]\n[testing]\nparallel=true\n')
    original = health.fingerprint(root)
    policy.write_text(
        PYTHON
        + 'profile="library"\n[display]\nmode="advanced"\n[consumer]\nextras=["a","b","a"]\n'
        + 'validate=[["ci/check"]]\n[testing]\nparallel=true\ndistribution="worksteal"\n'
        + "worker_mib=1024\nmax_workers=4\n[diagnostics]\npersist_logs=false\n"
        + "[environment]\ntermux_no_deps=false # default\n"
    )
    assert health.fingerprint(root) == original
    assert health.fingerprint(root, selection=()) != original


@pytest.mark.parametrize(
    "change",
    [
        '[consumer]\nextras=["a"]',
        '[consumer]\nsetup=[["ci/install"]]',
        '[consumer.provision]\nrequirements=["demo"]',
        "[testing]\nparallel=true",
        "[testing]\nincremental=true",
        "[environment]\ntermux_no_deps=true",
        'profile="application"',
        '[documentation]\ndoxygen_generate=true\ndoxygen_version="1.15.0"',
    ],
)
def test_changed_requirements(policy: Path, change: str) -> None:
    before = health.fingerprint(policy.parent)
    policy.write_text(PYTHON + change)
    assert health.fingerprint(policy.parent) != before


def test_setup_files_and_recursive_includes(policy: Path) -> None:
    root = policy.parent
    policy.write_text(
        PYTHON
        + '[consumer]\nsetup=[["bash","install.sh"]]\n[consumer.provision]\n'
        + 'requirements=["-r","dev.in"]\ntermux_requirements=["-candroid.txt","demo"]\n'
    )
    (root / "dev.in").write_text("--constraint=pins.txt\n")
    (root / "pins.txt").write_text("-r dev.in\n")
    for name in ("pins.txt", "android.txt", "install.sh"):
        before = health.fingerprint(root)
        (root / name).write_text("# changed\n")
        assert health.fingerprint(root) != before


def test_native_provisioning(policy: Path) -> None:
    base = 'schema_version=1\nlanguage="cpp"\n[native]\nsource_roots=["."]\n'
    policy.write_text(base)
    initial = health.fingerprint(policy.parent)
    policy.write_text(base + "[native.build]\njobs=6\n[native.testing]\ntimeout=10\n")
    assert health.fingerprint(policy.parent) == initial
    for change in ('[native.testing]\ngtest="system"', '[native.build]\ncompiler="clang"'):
        policy.write_text(base + change)
        assert health.fingerprint(policy.parent) != initial


@pytest.mark.parametrize(
    "invalid",
    [
        "[testing",
        "[testing]\nmax_workers=0",
        '[testing]\nparallel="true"',
        '[environment]\nconstraints="missing"',
        "[consumer]\nsetup=[42]",
        "[consumer.provision]\nrequirements=[]",
        "[consumer]\nextras=[false]",
    ],
)
def test_invalid_policy_cannot_qualify(policy: Path, invalid: str) -> None:
    policy.write_text(PYTHON + invalid)
    with pytest.raises(ValueError):
        health.fingerprint(policy.parent)


def test_legacy_receipt_requires_setup(policy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = policy.parent
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "prefix", str(root))
    monkeypatch.setattr(health, "host_readiness", lambda: 0)
    monkeypatch.setattr(health, "in_host_runtime", lambda: False)
    installed = Mock(version="1")
    installed.read_text.return_value = json.dumps(
        {"dir_info": {"editable": True}, "url": root.as_uri()}
    )
    monkeypatch.setattr(health.metadata, "distribution", lambda name: installed)
    receipt = baseline_path(root, root)
    legacy = environment.fingerprint(root, selection=()) + "\n[]\n"
    receipt.write_text(legacy)
    monkeypatch.setattr(sys, "argv", ["health", "--require-baseline"])
    assert health.main() == 1
    assert not health.current_install(root, ())
    policy.write_text(PYTHON + "[testing]\nmax_workers=3\n")
    assert health.main() == 1
    assert receipt.read_text() == legacy
    monkeypatch.setattr(sys, "argv", ["health", "--record", "--project"])
    assert health.main() == 0
    monkeypatch.setattr(sys, "argv", ["health", "--require-baseline"])
    policy.write_text(PYTHON + "[testing]\nmax_workers=6\n")
    assert health.main() == 0
    assert health.current_install(root, ())
    policy.write_text(PYTHON + "[testing]\nparallel=true\n")
    assert health.main() == 1
    assert not health.current_install(root, ())


@pytest.mark.parametrize("incremental", [False, True])
def test_execution_policy_invalidates_cache(
    policy: Path, monkeypatch: pytest.MonkeyPatch, incremental: bool
) -> None:
    # Hold the Git snapshot constant to isolate the incremental context component.
    monkeypatch.setattr(stage_cache, "snapshot", lambda *args: "same")
    cache = stage_cache.StageCache(policy.parent, {})
    key = cache.key(["pytest"], 30, entries={} if incremental else None)
    context = cache.parts["dependencies/config"]
    policy.write_text(PYTHON + '[testing]\ndistribution="loadfile"\n')
    new_key = cache.key(["pytest"], 30, entries={} if incremental else None)
    assert key and new_key and key != new_key
    assert context != cache.parts["dependencies/config"]


def test_release_binding_retains_raw_policy(policy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = policy.parent
    sha = "a" * 40
    monkeypatch.setattr(evidence, "checkout", lambda root: sha)
    monkeypatch.setattr(evidence, "commit_tree", lambda root, revision: "b" * 40)
    monkeypatch.setattr(evidence, "tooling", dict)
    monkeypatch.setattr(evidence, "interpreter", lambda root: Path(sys.executable))
    monkeypatch.setattr(
        evidence,
        "environment_receipt",
        lambda root, python: {"fingerprint": environment.fingerprint(root, portable=True)},
    )
    before = evidence.binding(root, "owner/repo", sha)
    policy.write_text(PYTHON + "[testing]\nworker_mib=512\n")
    after = evidence.binding(root, "owner/repo", sha)
    assert before["environment"] != after["environment"]
    with pytest.raises(ValueError, match="Qualification policy changed"):
        evidence.verify(dict(before, state="verified", issued=time.time()), after)
    with pytest.raises(ValueError, match="Portable evidence"):
        environment.fingerprint(root, portable=True, provisioning=provisioning_inputs)


def test_installed_environment_stays_bound(policy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = policy.parent
    package = Mock(metadata={"Name": "demo"}, version="1")
    files = {"RECORD": "one", "direct_url.json": "{}"}
    package.read_text.side_effect = files.get
    monkeypatch.setattr(environment.metadata, "distributions", lambda: [package])
    before = health.fingerprint(root)
    files["RECORD"] = "two"
    assert health.fingerprint(root) != before
    files["RECORD"] = "one"
    files["direct_url.json"] = '{"url":"file:///other"}'
    assert health.fingerprint(root) != before
    files["direct_url.json"] = "{}"
    assert health.fingerprint(root, tools={"pytest": "other"}) != before
    monkeypatch.setattr(sys, "prefix", str(root / "other"))
    assert health.fingerprint(root) != before
