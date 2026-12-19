"""Regression coverage for native performance evidence."""

import json
from pathlib import Path

import pytest

from forge_ci.optimize_metrics import analyze_traces, compare


def test_comparison(tmp_path: Path) -> None:
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(json.dumps({"median_seconds": 120}))
    after.write_text(json.dumps({"median_seconds": 80}))
    result = compare(before, after)
    assert result["saved_seconds"] == 40
    assert result["reduction_percent"] == pytest.approx(100 / 3)
    assert result["speedup"] == 1.5


def test_invalid_comparison(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps({"median_seconds": 0}))
    with pytest.raises(ValueError):
        compare(path, path)


def test_trace_aggregation(tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("a.json", "b.json")]
    event = {"name": "Source", "ph": "X", "dur": 20, "args": {"detail": "A.h"}}
    paths[0].write_text(json.dumps({"traceEvents": [event, event]}))
    paths[1].write_text(json.dumps({"traceEvents": [event]}))
    result = analyze_traces([*paths, paths[0]])
    assert result["headers"] == [
        {"path": "A.h", "trace_count": 2, "inclusive_microseconds": 60}
    ]
    assert result["observed_headers_per_trace"] == {str(p): 1 for p in paths}
