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


def test_mobile_worker_budget(tmp_path, monkeypatch):
    from dataclasses import replace

    monkeypatch.setenv("TERMUX_VERSION", "fixture")
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "512")
    host = detect(tmp_path, tmp_path)
    assert host.mobile
    mobile = replace(host, logical=8, affinity=6, physical=None, available_mib=2425, load=0)
    assert mobile.workers() == 1
    mobile = replace(mobile, peak_millicelsius=42000)
    assert mobile.workers() == 2
    assert mobile.workers(memory=256) == 6
    monkeypatch.setattr(parallel, "detect", lambda: mobile)
    monkeypatch.setattr(parallel.importlib.util, "find_spec", lambda name: True)
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    settings = {"parallel": True, "worker_mib": 256}
    assert parallel.allocation(settings, "auto", False)[0][1] == "6"
    monkeypatch.setattr(parallel, "detect", lambda: replace(mobile, available_mib=1800))
    assert parallel.allocation(settings, "auto", False)[0][1] == "5"
    assert parallel.allocation(settings, "8", False)[0][1] == "5"
    monkeypatch.setattr(parallel, "detect", lambda: replace(mobile, peak_millicelsius=None))
    assert not parallel.allocation(settings, "8", False)[0]
    assert replace(mobile, pressure=True).workers() == 1
    assert replace(mobile, quota=1.5).workers() == 1
    sensor = tmp_path / "class/thermal/thermal_zone0/temp"
    sensor.parent.mkdir(parents=True)
    sensor.write_text("85000")
    sensor.with_name("type").write_text("example-sensor")
    assert detect(tmp_path, tmp_path).peak_zone == "thermal_zone0 (example-sensor)"
    assert detect(tmp_path, tmp_path).hot
    assert replace(mobile, hot=True).workers() == 1
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    assert detect(tmp_path, tmp_path).restricted


def test_fixed_trip_exclusion_is_exact_and_local(tmp_path, monkeypatch):
    monkeypatch.setenv("TERMUX_VERSION", "fixture")
    monkeypatch.delenv("FORGE_FIXED_THERMAL_READING", raising=False)
    thermal = tmp_path / "class/thermal"
    trip = thermal / "thermal_zone61"
    trip.mkdir(parents=True)
    (trip / "type").write_text("cpu-hw-trip-0\n")
    (trip / "temp").write_text("105000")
    assert detect(tmp_path, tmp_path).hot
    monkeypatch.setenv("FORGE_FIXED_THERMAL_READING", "cpu-hw-trip-0:105000")
    isolated = detect(tmp_path, tmp_path)
    assert isolated.excluded_trip and isolated.peak_zone is None
    assert isolated.workers() == 1
    cpu = thermal / "thermal_zone1"
    cpu.mkdir()
    (cpu / "type").write_text("cpu0")
    (cpu / "temp").write_text("42000")
    active = detect(tmp_path, tmp_path)
    assert active.peak_millicelsius == 42000 and not active.hot
    (cpu / "temp").write_text("105000")
    assert detect(tmp_path, tmp_path).hot
    (cpu / "temp").write_text("42000")
    (trip / "temp").write_text("105001")
    assert detect(tmp_path, tmp_path).hot


def test_multiple_fixed_trips_leave_unlisted_channels_active(tmp_path, monkeypatch):
    monkeypatch.setenv("TERMUX_VERSION", "fixture")
    monkeypatch.setenv("FORGE_FIXED_THERMAL_READING", "cpu-hw-trip-0:105000, cpu-hw-trip-1:105000")
    thermal = tmp_path / "class/thermal"
    for index in range(3):
        zone = thermal / f"thermal_zone{index}"
        zone.mkdir(parents=True)
        (zone / "type").write_text(f"cpu-hw-trip-{index}")
        (zone / "temp").write_text("105000")
    capacity = detect(tmp_path, tmp_path)
    assert capacity.excluded_trip
    assert "cpu-hw-trip-0" in capacity.excluded_trip
    assert "cpu-hw-trip-1" in capacity.excluded_trip
    assert capacity.hot and capacity.peak_zone == "thermal_zone2 (cpu-hw-trip-2)"
    (thermal / "thermal_zone2/temp").write_text("42000")
    assert not detect(tmp_path, tmp_path).hot


def test_mobile_paired_trip_signature(tmp_path, monkeypatch):
    """Require both CPU clusters and honor explicit configuration."""
    monkeypatch.setenv("TERMUX_VERSION", "fixture")
    monkeypatch.delenv("FORGE_FIXED_THERMAL_READING", raising=False)
    thermal = tmp_path / "class/thermal"
    for index, (name, value) in enumerate(
        [
            ("cpu-hw-trip-0", 105000),
            ("cpu-hw-trip-1", 105000),
            ("cpu-0-0-0", 48000),
            ("cpu-1-1-0", 36000),
            ("gpuss-2", 35000),
        ]
    ):
        zone = thermal / f"thermal_zone{index}"
        zone.mkdir(parents=True)
        (zone / "type").write_text(name)
        (zone / "temp").write_text(str(value))
        if index == 2:
            assert detect(tmp_path, tmp_path).hot
    capacity = detect(tmp_path, tmp_path)
    assert capacity.excluded_trip and capacity.excluded_trip.count("(auto)") == 2
    assert capacity.peak_millicelsius == 48000 and not capacity.hot
    monkeypatch.setenv("FORGE_FIXED_THERMAL_READING", "off")
    assert detect(tmp_path, tmp_path).hot
    monkeypatch.setenv("FORGE_FIXED_THERMAL_READING", "cpu-hw-trip-0:105000")
    assert detect(tmp_path, tmp_path).hot
    monkeypatch.delenv("FORGE_FIXED_THERMAL_READING")
    (thermal / "thermal_zone4/temp").write_text("85000")
    assert detect(tmp_path, tmp_path).hot
    (thermal / "thermal_zone4/temp").write_text("35000")
    (thermal / "thermal_zone1/temp").write_text("104999")
    assert detect(tmp_path, tmp_path).hot


@pytest.mark.parametrize("workers", ["1", "8", "auto", None])
@pytest.mark.parametrize("force", [False, True])
def test_fresh_qualification_preserves_selection(tmp_path, workers, force):
    from forge_ci.cli import qualification_argv

    argv = qualification_argv(tmp_path, workers, True, force=force)
    assert ("--force" in argv) is force
    assert ("--no-cache-results" in argv) is force
    assert "--plain" in argv
    assert "--evidence-repository" not in argv
    if workers is None:
        assert "--workers" not in argv
    else:
        assert argv[-2:] == ["--workers", workers]


def test_platform_fallback(monkeypatch):
    from forge_core import resources

    def missing():
        raise ImportError

    monkeypatch.delenv("FORGE_FIXED_THERMAL_READING", raising=False)
    monkeypatch.setattr(resources, "performance_api", missing)
    monkeypatch.setattr(resources, "read", lambda path: "")
    assert detect().source == "standalone"


def test_explicit_workers_ignore_history_but_honor_limits(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    monkeypatch.setattr(parallel.importlib.util, "find_spec", lambda name: True)
    monkeypatch.setattr(parallel, "history", lambda *args: 1)
    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "512")
    host = Capacity(8, 8, 4, 8, 4096, 0, 20, False, False, False)
    monkeypatch.setattr(parallel, "detect", lambda: host)
    settings = {"parallel": True}
    options, _, _ = parallel.schedule(tmp_path, settings, "8", False, True, "all", "root")
    assert options[:2] == ["-n", "2"]
    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "5000")
    assert not parallel.allocation(settings, "8", False)[0]


def test_live_thresholds_and_disabled_monitor(monkeypatch):
    from forge_core.monitor import StageMonitor, warning

    monkeypatch.setenv("FORGE_THERMAL_LIMIT_C", "75")
    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "100")
    assert warning(75, None) == "thermal limit"
    assert warning(None, 99 * 1024**2) == "low memory"
    assert not warning(None, None)
    monkeypatch.setenv("FORGE_TELEMETRY", "0")
    monitor = StageMonitor(42)
    monitor.start()
    assert monitor.finish() == "" and monitor.thread.ident is None


@pytest.mark.parametrize(
    ("changes", "workers", "factor"),
    [
        ({"affinity": 4}, 4, "affinity"),
        ({"physical": 3}, 3, "physical"),
        ({"quota": 2.9}, 2, "quota"),
        ({"load": 8}, 4, "load"),
        ({"available_mib": None}, 1, "unknown_memory"),
        ({"available_mib": 600}, 1, "memory"),
        ({"peak_millicelsius": None}, 1, "unknown_thermal"),
        ({"peak_millicelsius": 0}, 1, "unknown_thermal"),
        ({"pressure": True}, 1, "pressure"),
        ({"restricted": True}, 1, "restricted"),
        ({"hot": True}, 1, "thermal"),
    ],
)
def test_native_safety_bounds(changes, workers, factor, monkeypatch):
    from dataclasses import replace

    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "512")
    host = Capacity(8, 8, 8, None, 8192, 0, 0, False, False, False, True, 45000)
    decision = replace(host, **changes).allocate(12, 256, requested=10)
    assert decision.allocated == workers
    assert factor in decision.limiting_factors


def test_android_capacity_and_observed_throughput(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "512")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    monkeypatch.setattr(parallel.importlib.util, "find_spec", lambda name: True)
    host = Capacity(12, 12, 12, None, 9728, 0, 0, False, False, False, True, 42000)
    monkeypatch.setattr(parallel, "detect", lambda: host)
    settings = {"parallel": True}

    def schedule(request):
        return parallel.schedule(tmp_path, settings, request, False, True, "all", "root")

    options, reason, observation = schedule("auto")
    assert options[:2] == ["-n", "12"]
    assert "mobile cap" not in reason
    selection, count = observation
    for _ in range(2):
        parallel.history(tmp_path, selection, count, elapsed=18.0)
        parallel.history(tmp_path, selection, 9, elapsed=14.0)
    assert schedule("auto")[0][1] == "9"
    assert schedule("11")[0][1] == "11"
    assert schedule("24")[0][1] == "12"
    settings["max_workers"] = 6
    assert schedule("11")[0][1] == "6"


def test_nested_native_pool_and_constrained_host(tmp_path, monkeypatch):
    from forge_core.resources import limit_nested

    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.delenv("FORGE_NESTED_WORKER", raising=False)
    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "512")
    environment = {"OMP_NUM_THREADS": "16"}
    limit_nested(environment, 1)
    assert environment == {"OMP_NUM_THREADS": "16"}
    limit_nested(environment, 4)
    assert set(environment.values()) == {"1"}
    assert environment["CMAKE_BUILD_PARALLEL_LEVEL"] == "1"
    assert environment["CTEST_PARALLEL_LEVEL"] == "1"
    monkeypatch.setenv("FORGE_NESTED_WORKER", environment["FORGE_NESTED_WORKER"])
    assert detect(tmp_path, tmp_path).restricted
    host = Capacity(32, 16, 16, 6.5, 2048, 8192, 0, False, False, False)
    assert host.allocate(None, 512, requested=24).allocated == 3
    assert host.allocate(None, 256, requested=24).allocated == 6
    assert host.allocate(None, 1024, requested=24).allocated == 1
