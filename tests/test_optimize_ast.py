"""Exercise forward declaration extraction with a real compiler."""

import shutil
from pathlib import Path

import pytest

from forge_ci.optimize_ast import scan_header
from forge_ci.optimize_declarations import Declaration, render


def test_real_header(tmp_path: Path) -> None:
    compiler = shutil.which("clang++")
    if compiler is None:
        pytest.skip("Clang unavailable")
    (tmp_path / "Other.h").write_text("struct Foreign {};\n")
    header = tmp_path / "Geometry.h"
    header.write_text(
        '#include "Other.h"\n'
        "namespace earth {\n"
        "struct Geometry { struct Nested {}; };\n"
        "class Viewer {};\n"
        "template<class T> struct Generic {};\n"
        "namespace { struct Hidden {}; }\n"
        "}\n"
    )
    records = scan_header(header, ["-std=c++20"], compiler=compiler)
    assert records == {
        Declaration(("earth",), "Geometry", "struct"),
        Declaration(("earth",), "Viewer", "class"),
    }
    assert "struct Geometry;" in render(records)
