"""Regression tests for conservative forward declaration rendering."""

from pathlib import Path

import pytest

from forge_ci.optimize_declarations import Declaration, render, update_header


def test_render_is_deterministic() -> None:
    """Ordering and duplicate input do not affect generated headers."""
    point = Declaration(("earthforge", "geometry"), "Point", "class")
    bounds = Declaration(("earthforge", "geometry"), "Bounds", "struct")
    result = render([point, bounds, point])
    assert result == render([bounds, point])
    assert "namespace earthforge::geometry { class Point; }" in result
    assert "namespace earthforge::geometry { struct Bounds; }" in result
    assert result.count("class Point;") == 1


def test_preview_and_unchanged_header(tmp_path: Path) -> None:
    """Preview does not write and unchanged application preserves timestamps."""
    path = tmp_path / "GeometryFwd.h"
    content = render([Declaration((), "Point", "class")])
    assert update_header(path, content)
    assert not path.exists()
    assert update_header(path, content, apply=True)
    timestamp = path.stat().st_mtime_ns
    assert not update_header(path, content, apply=True)
    assert path.stat().st_mtime_ns == timestamp


def test_unmanaged_header_is_protected(tmp_path: Path) -> None:
    """Never overwrite a manually maintained header."""
    path = tmp_path / "GeometryFwd.h"
    path.write_text("// Manual header", encoding="utf-8")
    with pytest.raises(ValueError, match="unmanaged"):
        update_header(path, render([]), apply=True)
    assert path.read_text(encoding="utf-8") == "// Manual header"


def test_unsupported_declaration_is_rejected() -> None:
    """Unsupported declaration categories must not produce invalid C++."""
    with pytest.raises(ValueError, match="Unsupported"):
        render([Declaration((), "Value", "enum")])
