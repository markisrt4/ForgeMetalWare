"""Real compiler coverage for implementation-only include relocation."""

import json
import shutil
from pathlib import Path

import pytest

from forge_ci.optimize_includes import propose_implementation_include, propose_include
from forge_ci.optimize_validate import validate_proposals


def test_relocation(tmp_path: Path) -> None:
    compiler = shutil.which("clang++")
    if compiler is None:
        pytest.skip("Clang unavailable")
    (tmp_path / "Geometry.h").write_text("#pragma once\nstruct Geometry { int x; };\n")
    (tmp_path / "GeometryFwd.h").write_text("#pragma once\nstruct Geometry;\n")
    header = tmp_path / "Viewer.h"
    header.write_text('#pragma once\n#include "Geometry.h"\nint read(Geometry*);\n')
    source = tmp_path / "Viewer.cpp"
    source.write_text('#include "Viewer.h"\nint read(Geometry* g) { return g->x; }\n')
    consumer = tmp_path / "Consumer.cpp"
    consumer.write_text('#include "Viewer.h"\nint use(Geometry* g) { return read(g); }\n')
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": str(unit),
                    "arguments": [compiler, "-std=c++20", "-c", str(unit)],
                }
                for unit in (source, consumer)
            ]
        )
    )
    replacement = propose_include(header, "Geometry.h", "GeometryFwd.h")
    addition = propose_implementation_include(source, "Geometry.h")
    assert addition is not None
    validate_proposals([replacement, addition], database, [source, consumer], compiler=compiler)
    assert header.read_text() == replacement.original
    assert source.read_text() == addition.original


def test_existing_include(tmp_path: Path) -> None:
    source = tmp_path / "Viewer.cpp"
    source.write_text('#include "Geometry.h"\n')
    assert propose_implementation_include(source, "Geometry.h") is None
