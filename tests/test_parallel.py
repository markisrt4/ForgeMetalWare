"""Worker allocation regression tests."""

import pytest

from forge_ci_engine import parallel
from forge_core.resources import Capacity, detect


def test_limits(tmp_path):
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text("MemAvailable: 8388608 kB")
    cg = tmp_path / "fs/cgroup"
    cg.mkdir(parents=True)
    (cg / "cpu.max").write_text("250000 100000")
    (cg / "memory.max").write_text(str(2**31))
    (cg / "memory.current").write_text(str(2**30))
    result = detect(proc, tmp_path)
    assert result.quota == 2.5 and result.available_mib == 1024
    assert result.workers() == 1


def test_scheduling(monkeypatch):
    monkeypatch.setattr(
        parallel,
        "detect",
        lambda: Capacity(16, 8, 8, 4, 8192, 0, 0, False, False, False),
    )
    monkeypatch.setattr(parallel.importlib.util, "find_spec", lambda name: True)
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    settings = {"parallel": True}
    assert parallel.allocation(settings, "auto", False)[0] == [
        "-n",
        "4",
        "--dist",
        "loadscope",
    ]
    assert parallel.allocation(settings, "2", False)[0][1] == "2"
    assert not parallel.allocation(settings, "1", False)[0]
    assert not parallel.allocation(settings, None, True)[0]
    assert not parallel.allocation(dict(settings, exclusive=["usb"]), None, False)[0]
    with pytest.raises(ValueError):
        parallel.allocation(settings, "0", False)


def test_history_requires_repeated_observations(tmp_path, monkeypatch):
    from forge_ci_engine.history import history

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    for n in (1, 2):
        history(tmp_path, ["unit"], n, float(n))
    assert history(tmp_path, ["unit"], 2) == 2
    for n in (1, 2):
        history(tmp_path, ["unit"], n, float(n))
    assert history(tmp_path, ["unit"], 2) == 1
    assert history(tmp_path, ["other"], 2) == 2
