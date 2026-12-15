"""Regression tests for structured advanced correction review."""

import json
from pathlib import Path

import pytest

from forge_ci.advanced_diagnostics import Diagnostic, parse_diagnostics
from forge_ci.advanced_plan import plan


def test_parse_diagnostics() -> None:
    """Read structured Ruff locations."""
    output = json.dumps(
        [{"code": "TRY004", "filename": "a.py", "location": {"row": 2, "column": 5}}]
    )
    assert parse_diagnostics(output) == [Diagnostic("TRY004", "a.py", 2, 5)]


def test_invalid_location() -> None:
    """Reject boolean coordinates."""
    output = json.dumps(
        [{"code": "TRY004", "filename": "a.py", "location": {"row": True, "column": 5}}]
    )
    with pytest.raises(ValueError):
        parse_diagnostics(output)


def test_plan_is_read_only(tmp_path: Path) -> None:
    """Produce a candidate without modifying its source."""
    path = tmp_path / "a.py"
    source = 'if not isinstance(value, str):\n    raise ValueError("bad")\n'
    path.write_text(source, encoding="utf-8")
    candidates = plan(tmp_path, [Diagnostic("TRY004", str(path), 2, 5)])
    assert candidates[0].edit is not None
    assert path.read_text(encoding="utf-8") == source


def test_outside_repository(tmp_path: Path) -> None:
    """Do not propose edits to source outside the repository."""
    root = tmp_path / "repo"
    root.mkdir()
    path = tmp_path / "outside.py"
    path.write_text("raise ValueError('bad')\n", encoding="utf-8")
    assert plan(root, [Diagnostic("TRY004", str(path), 1, 1)])[0].edit is None
