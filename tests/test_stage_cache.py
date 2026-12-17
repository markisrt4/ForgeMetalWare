"""Regression coverage for local stage result reuse."""

import subprocess

from forge_ci import stage_cache
from forge_ci.aggregate import validation_summary


def test_stage_cache_matches_clean_checkout_and_execution_inputs(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "tracked.py").write_text("x = 1\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "tracked.py"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "-qm",
            "Initial",
        ],
        cwd=root,
        check=True,
    )
    monkeypatch.setattr(stage_cache, "fingerprint", lambda _root: "test-environment")
    environment = {"XDG_CACHE_HOME": str(tmp_path / "cache")}
    cache = stage_cache.StageCache(root, environment)
    command = ["python", "-m", "pytest"]
    key = cache.key(command, 300)
    assert key is not None
    assert cache.lookup("pytest", key) is None
    cache.record("pytest", key)
    assert cache.lookup("pytest", key) is not None
    assert cache.lookup("mypy", key) is None
    assert cache.key(command, 600) != key
    assert cache.key([*command, "tests"], 300) != key
    assert (
        stage_cache.StageCache(root, {**environment, "TZ": "UTC"}).key(command, 300)
        != key
    )
    (root / "tracked.py").write_text("x = 2\n")
    dirty = cache.key(command, 300)
    assert dirty and dirty != key
    cache.record("pytest", dirty)
    assert cache.lookup("pytest", key)
    assert cache.lookup("pytest", dirty)
    (root / "untracked").write_text("test")
    assert cache.key(command, 300) != dirty
    (root / "untracked").unlink()
    assert (
        stage_cache.StageCache(root, {**environment, "SSH_AUTH_SOCK": "changed"}).key(
            command, 300
        )
        == dirty
    )
    (root / "tracked.py").unlink()
    assert cache.key(command, 300) not in {key, dirty}


def test_cached_stage_is_reported_as_successful():
    summary = validation_summary([("pytest", "CACHED PASS", 0.0, 0)], 0)
    assert "CACHED PASS  pytest" in summary
    assert "Cached passes: 1" in summary
    assert "Overall result: PASSED" in summary


def test_prompt_churn_and_miss_diagnostics(tmp_path, monkeypatch):
    """Shell timing is incidental, while unknown application inputs matter."""
    monkeypatch.setattr(stage_cache, "snapshot", lambda root: "source")
    monkeypatch.setattr(stage_cache, "fingerprint", lambda root: "dependencies")
    environment = {
        "XDG_CACHE_HOME": str(tmp_path),
        "STARSHIP_DURATION": "100",
        "APP_MODE": "sensitive-example",
    }
    cache = stage_cache.StageCache(tmp_path, environment)
    command = ["python", "-m", "pytest"]
    key = cache.key(command, 0)
    assert key and cache.record("pytest", key)
    environment.update(STARSHIP_DURATION="200", SHLVL="4", SSH_AGENT_PID="10")
    assert cache.key(command, 0) == key
    assert cache.lookup("pytest", key)
    environment["APP_MODE"] = "new-value"
    assert cache.key(command, 0) != key
    assert cache.explain("pytest") == "changed: environment"
    assert not cache.record("pytest", key)
    record = next(cache.directory.glob("pytest-*.json")).read_text()
    assert "sensitive-example" not in record
    assert "APP_MODE" not in record
