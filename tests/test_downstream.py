"""Downstream candidate qualification without hosted operations."""

from graphlib import CycleError
from pathlib import Path

import pytest

from forge_release.registry import release_impact

MATH = "markisrt4/libMathForge"


def registry(tmp_path: Path, *, cycle: bool = False) -> Path:
    path = tmp_path / "repositories.toml"
    path.write_text(
        "schema_version = 1\n"
        + "".join(
            f'[repositories.{key}]\nrelease = {{branch="main", pins="contract"}}\n'
            for key in ("libMathForge", "libEarthForge", "Atlas", "Unrelated")
        )
        + '[release_dependencies]\nlibEarthForge = ["libMathForge"]\nAtlas = ["libEarthForge"]\n'
        + ('libMathForge = ["Atlas"]\n' if cycle else "")
    )
    return path


def test_release_impact(tmp_path: Path) -> None:
    path = registry(tmp_path)
    earth, atlas = release_impact(path, MATH, {"libEarthForge": "ignored"})
    assert earth["direct"] and earth["policy"] == "ignored"
    assert atlas["via"] == ["libEarthForge"] and not atlas["direct"]
    assert atlas["policy"] == "required"
    for invalid in ({"Unrelated": "ignored"}, {"Atlas": "optional"}):
        with pytest.raises(ValueError):
            release_impact(path, MATH, invalid)
    with pytest.raises(CycleError):
        release_impact(registry(tmp_path, cycle=True), MATH, {})
