"""Regression coverage for optional performance reporting."""

from pathlib import Path
from types import ModuleType

import pytest

from forge_ci.performance_report import render
from forge_core.executions import performance_by_stage, performance_summary
from forge_core.live_report import LiveReport, StageEvent
from forge_core.monitor import StageMonitor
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


def test_clipboard_compacts_performance_records() -> None:
    import json

    from forge_core.clipboard_progress import (
        compact_performance,
        compact_pytest,
        summarize,
    )

    report = {
        "schema_version": 1,
        "count": 12,
        "peaks": {
            "minimum_available_bytes": 1024**3,
            "tree_summed_rss_bytes": 512 * 1024**2,
            "temperature_celsius": 72.5,
        },
        "tree_cpu": {
            "average_percent": 40.0,
            "peak_percent": 80.0,
        },
        "partial_tree_intervals": 2,
        "provenance": {"backend": "forge-platform"},
    }

    raw = "Forge peaks " + json.dumps(report)
    compact = compact_performance(raw)

    assert compact.startswith("Forge command performance: ")
    assert "12 samples" in compact
    assert "512.0 MiB" in compact
    assert "72.5 C" in compact
    assert "Tree CPU peak 80.0%" in compact
    assert "2 partial tree intervals" in compact
    assert "forge-platform" in compact

    data = (raw + "\n").encode()
    for formatter in (compact_pytest, summarize):
        output = formatter(data)
        assert b"Forge peaks {" not in output
        assert b"Forge command performance:" in output

    assert compact_performance("Forge peaks invalid") == "Forge peaks invalid"
    assert compact_performance("ERROR: build failed") == "ERROR: build failed"


def test_quality_report_compacts_aggregate_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import json

    from forge_core.clipboard import quality_report

    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "failures")

    report = {
        "schema_version": 1,
        "count": 5,
        "peaks": {
            "tree_summed_rss_bytes": 512 * 1024**2,
            "temperature_celsius": 72.5,
        },
        "provenance": {"backend": "forge-platform"},
    }

    record = ("Forge peaks " + json.dumps(report) + "\n").encode()
    raw = b"Example diagnostic\n" + record

    output = quality_report(
        tmp_path,
        io.BytesIO(raw),
        [("pytest", 0, len(raw))],
        "Validation failed",
        None,
    )

    assert b"Forge peaks {" not in output
    assert output.count(b"Forge command performance:") == 1
    assert b"512.0 MiB" in output
    assert b"72.5 C" in output
    assert b"Example diagnostic" in output
    assert b"forge-platform" in output
