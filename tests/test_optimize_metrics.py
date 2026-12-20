"""Regression coverage for native performance evidence."""

import json
from pathlib import Path

import pytest

from forge_ci.optimize_metrics import compare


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
