"""Regression coverage for advanced correction planning."""

import pytest

from forge_ci.advanced_fix import Edit, apply_edits, exception_edit


def test_exception_candidate() -> None:
    """Preserve surrounding source while identifying a reviewable edit."""
    source = 'if not isinstance(value, str):\n    raise ValueError("bad")  # keep\n'
    edit = exception_edit(source, 2, 5)
    assert edit is not None
    assert apply_edits(source, [edit]) == source.replace("ValueError", "TypeError")


def test_unrelated_exception() -> None:
    """Do not rewrite unrelated exception classes."""
    assert exception_edit("raise RuntimeError('bad')\n", 1, 1) is None


def test_overlapping_edits() -> None:
    """Reject conflicting source replacements."""
    with pytest.raises(ValueError):
        apply_edits("value = 1\n", [Edit(0, 5, "x"), Edit(2, 4, "y")])


def test_invalid_syntax() -> None:
    """Reject transformations that produce invalid Python."""
    with pytest.raises(SyntaxError):
        apply_edits("value = 1\n", [Edit(0, 5, ")")])
