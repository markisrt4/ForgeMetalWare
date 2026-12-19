"""Regression coverage for validated source application."""

from pathlib import Path
import subprocess

import pytest

from forge_ci import optimize_apply
from forge_ci.optimize_includes import IncludeProposal


@pytest.fixture
def proposals(tmp_path: Path) -> list[IncludeProposal]:
    """Create two independent source changes."""
    result = []
    for name in ("A.h", "B.h"):
        path = tmp_path / name
        path.write_text("original\n", encoding="utf-8")
        result.append(IncludeProposal(path, "original\n", "proposed\n"))
    return result


def test_apply(proposals: list[IncludeProposal], monkeypatch: pytest.MonkeyPatch) -> None:
    """Apply only after successful validation."""
    monkeypatch.setattr(optimize_apply, "validate_proposals", lambda *a, **kw: None)
    optimize_apply.apply_proposals(proposals, Path("db"), [Path("source.cpp")])
    assert all(p.path.read_bytes() == b"proposed\n" for p in proposals)


def test_validation_failure(
    proposals: list[IncludeProposal], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leave sources untouched when compilation fails."""
    def fail(*args: object, **kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, "clang++")

    monkeypatch.setattr(optimize_apply, "validate_proposals", fail)
    with pytest.raises(subprocess.CalledProcessError):
        optimize_apply.apply_proposals(proposals, Path("db"), [Path("source.cpp")])
    assert all(p.path.read_bytes() == b"original\n" for p in proposals)


def test_rollback(proposals: list[IncludeProposal], monkeypatch: pytest.MonkeyPatch) -> None:
    """Restore earlier writes when a later replacement fails."""
    monkeypatch.setattr(optimize_apply, "validate_proposals", lambda *a, **kw: None)
    replace = optimize_apply._replace

    def fail_second(path: Path, content: bytes) -> None:
        if path == proposals[1].path:
            raise OSError("simulated write failure")
        replace(path, content)

    monkeypatch.setattr(optimize_apply, "_replace", fail_second)
    with pytest.raises(OSError):
        optimize_apply.apply_proposals(proposals, Path("db"), [Path("source.cpp")])
    assert all(p.path.read_bytes() == b"original\n" for p in proposals)


def test_stale_source(
    proposals: list[IncludeProposal], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject changes made after proposal creation."""
    monkeypatch.setattr(optimize_apply, "validate_proposals", lambda *a, **kw: None)
    proposals[1].path.write_bytes(b"new edit\n")
    with pytest.raises(ValueError, match="Source changed"):
        optimize_apply.apply_proposals(proposals, Path("db"), [Path("source.cpp")])
    assert proposals[0].path.read_bytes() == b"original\n"
    assert proposals[1].path.read_bytes() == b"new edit\n"
