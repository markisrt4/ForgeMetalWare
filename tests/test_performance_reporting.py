"""Regression coverage for optional performance reporting."""

from types import ModuleType

import pytest

from forge_ci.performance_report import render
from forge_core.monitor import StageMonitor
from forge_core.executions import performance_by_stage, performance_summary
from forge_core.live_report import LiveReport, StageEvent
from forge_core.resources import _probe_performance, performance_api


def test_weighted_stage_summary() -> None:
    commands = [
        {
            "stage": "build",
            "report": {
                "schema_version": 1,
                "count": 2,
                "peaks": {"tree_summed_rss_bytes": 100, "minimum_available_bytes": 900},
                "tree_cpu": {"average_percent": 200, "peak_percent": 300, "observed_seconds": 2},
            },
        },
        {
            "stage": "build",
            "report": {
                "schema_version": 1,
                "count": 3,
                "peaks": {"tree_summed_rss_bytes": 200, "minimum_available_bytes": 800},
                "tree_cpu": {"average_percent": 100, "peak_percent": 150, "observed_seconds": 8},
            },
        },
    ]
    result = performance_summary(commands)
    assert result["samples"] == 5
    assert result["sampled_extrema"] == {
        "tree_summed_rss_bytes": 200,
        "minimum_available_bytes": 800,
    }
    assert result["utilization"]["tree_cpu"] == {
        "average_percent": 120,
        "peak_percent": 300,
        "observed_seconds": 10,
    }
    assert performance_by_stage(commands) == {"build": result}


def test_missing_and_incompatible_observations() -> None:
    result = performance_summary(
        [
            {"report": {"schema_version": 2, "count": 10}},
            {"report": {"schema_version": 1, "count": 0}},
            {"report": {"schema_version": 1, "count": 1, "peaks": {"temperature_celsius": None}}},
        ]
    )
    assert result["samples"] == 1
    assert result["sampled_extrema"] == {}
    assert result["utilization"] == {}


def test_incompatible_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    _probe_performance.cache_clear()
    try:
        monkeypatch.setattr("importlib.import_module", lambda name: ModuleType(name))
        with pytest.raises(ImportError, match="Incompatible"):
            performance_api()
    finally:
        _probe_performance.cache_clear()


def test_disabled_sampler(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE_TELEMETRY", "0")
    monitor = StageMonitor(1)
    monitor.start()
    assert monitor.thread.ident is None
    assert monitor.finish() == ""


def test_stale_live_sink() -> None:
    renderer = LiveReport(plain=True)
    renderer.stage(StageEvent("build", "RUN"))
    sink = renderer.performance_sink()
    sink('Forge live {"tree_cpu_percent": 12}')
    assert renderer.performance_latest == {"tree_cpu_percent": 12}
    renderer.stage(StageEvent("build", "PASS"))
    renderer.stage(StageEvent("test", "RUN"))
    sink('Forge live {"tree_cpu_percent": 99}')
    assert renderer.performance_latest == {}


def test_partial_sampling_coverage() -> None:
    result = performance_summary(
        [{"report": {"schema_version": 1, "count": 13, "partial_tree_intervals": 12}}]
    )
    assert result["sample_intervals"] == 12
    assert result["partial_tree_intervals"] == 12
    assert result["utilization"] == {}


def test_history_presentation() -> None:
    output = render(
        [
            {"adapter": "python", "revision": "abc", "status": 0},
            {
                "adapter": "native",
                "performance": {
                    "stages": {
                        "build": {
                            "samples": 13,
                            "sample_intervals": 12,
                            "partial_tree_intervals": 12,
                        }
                    }
                },
            },
        ]
    )
    assert "No retained performance observations" in output
    assert "partial tree intervals 12/12" in output
    assert "Sampled tree CPU: unavailable" in output
