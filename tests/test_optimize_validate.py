"""Native compiler regression fixtures for include optimization."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from forge_ci.optimize_includes import propose_include
from forge_ci.optimize_validate import validate_proposals


@pytest.mark.parametrize("member", ["Geometry* geometry;", "Geometry geometry;"])
def test_clang_overlay(tmp_path: Path, member: str) -> None:
    """Accept incomplete pointer types and reject incomplete value types."""
    compiler = shutil.which("clang++")
    if compiler is None:
        pytest.skip("Clang is not installed")
    (tmp_path / "Geometry.h").write_text("#pragma once\nstruct Geometry {};\n", encoding="utf-8")
    (tmp_path / "GeometryFwd.h").write_text("#pragma once\nstruct Geometry;\n", encoding="utf-8")
    header = tmp_path / "Viewer.h"
    original = f'#include "Geometry.h"\nstruct Viewer {{ {member} }};\n'
    header.write_text(original, encoding="utf-8")
    source = tmp_path / "Viewer.cpp"
    source.write_text('#include "Viewer.h"\n', encoding="utf-8")
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": str(source),
                    "arguments": [compiler, "-std=c++20", "-c", str(source), "-o", "Viewer.o"],
                }
            ]
        ),
        encoding="utf-8",
    )
    proposal = propose_include(header, "Geometry.h", "GeometryFwd.h")
    if "*" in member:
        validate_proposals([proposal], database, [source], compiler=compiler)
    else:
        with pytest.raises(subprocess.CalledProcessError):
            validate_proposals([proposal], database, [source], compiler=compiler)
    assert header.read_text(encoding="utf-8") == original
    assert not (tmp_path / "Viewer.o").exists()
