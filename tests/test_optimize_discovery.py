"""Regression tests for conservative include discovery."""

from pathlib import Path

import pytest

from forge_ci.optimize_discovery import discover_candidates


def test_discovery(tmp_path: Path) -> None:
    """Discover unique literal includes without modifying files."""
    original = '#include "Geometry.h"\nclass Viewer;\n'
    first = tmp_path / "A.h"
    second = tmp_path / "B.hpp"
    for path in (first, second):
        path.write_text(original, encoding="utf-8")
    proposals = discover_candidates(
        [second, first, first], "Geometry.h", "GeometryFwd.h"
    )
    assert [proposal.path for proposal in proposals] == [first, second]
    assert all('+#include "GeometryFwd.h"' in item.preview() for item in proposals)
    assert first.read_text(encoding="utf-8") == original
    assert second.read_text(encoding="utf-8") == original


def test_skip_ambiguous_includes(tmp_path: Path) -> None:
    """Do not propose repeated includes or edits to generated headers."""
    paths = [tmp_path / name for name in ("GeometryFwd.h", "Geometry.h", "Other.h")]
    for path in paths:
        path.write_text('#include "Geometry.h"\n' * 2, encoding="utf-8")
    assert not discover_candidates(paths, "Geometry.h", "GeometryFwd.h")


def test_invalid_forward_name() -> None:
    """Reject invalid replacement names even without input files."""
    with pytest.raises(ValueError):
        discover_candidates([], "Geometry.h", "Other.h")
