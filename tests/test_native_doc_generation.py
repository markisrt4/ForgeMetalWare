"""Exercise the public generation command with real Clang ASTs."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from forge_ci.cli import main
from forge_ci.native_docs import documentation


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Track headers in a standalone C++ checkout."""
    if not shutil.which("clang++"):
        pytest.skip("clang++ unavailable")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "cpp"\n[native]\nsource_roots = ["include"]\n'
    )
    (tmp_path / "Doxyfile").write_text("PROJECT_NAME = Example\n")
    directory = tmp_path / "include"
    directory.mkdir()
    (directory / "other.hpp").write_text("struct Other {};\n")
    (directory / "api.hpp").write_text(
        "// café\ntemplate<class T>\nstruct DataStore {\n  T item_count;\n"
        "  /** Read data.\n   * @param[in] index Zero based.\n   */\n"
        "  T read(int index, bool refresh) const;\n  void reset();\n};\n"
    )
    for command in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.email=test@example.org", "-c", "user.name=test", "commit", "-qm", "fixture"],
    ):
        subprocess.run(["git", *command], cwd=tmp_path, check=True)
    return tmp_path


def generate(root: Path, *args: str) -> int:
    """Run through normal argument dispatch."""
    from unittest.mock import patch

    with patch.object(sys, "argv", ["forge-ci", "--repo", str(root), "docs-generate", *args]):
        return main()


def test_preview_and_apply(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = project / "include/api.hpp"
    before = path.read_bytes()
    selection = ["--file", "include/api.hpp"]
    assert generate(project, *selection) == 0
    preview = capsys.readouterr().out
    assert "other.hpp" not in preview
    assert generate(project, *selection, "--dry-run") == 0
    assert capsys.readouterr().out == preview
    assert path.read_bytes() == before
    assert generate(project, *selection, "--apply") == 0
    result = path.read_text()
    for field in (
        "@brief Data store.",
        "@tparam T",
        "@brief Item count (T)",
        "@param refresh",
        "@return",
    ):
        assert any(field in line and "FORGE_DOC_REQUIRED" in line for line in result.splitlines())
    assert result.count("@param[in] index Zero based.") == 1
    assert result.count("@return") == 1
    assert result.count("@param") == 2
    assert "T read(int index, bool refresh) const;" in result
    assert generate(project, *selection, "--apply") == 0
    assert path.read_text() == result
    assert (project / "include/other.hpp").read_text() == "struct Other {};\n"


def test_changed_and_preservation(project: Path) -> None:
    path = project / "include/other.hpp"
    path.write_bytes(b"/// Existing.\r\n/// @return Count.\r\nint count();\r\nvoid clear();\r\n")
    assert generate(project, "--apply", "--changed-only") == 0
    first = path.read_bytes()
    assert first.startswith(b"/// Existing.\r\n/// @return Count.\r\nint count();\r\n")
    assert b"@brief Clear." in first and b"\n" not in first.replace(b"\r\n", b"")
    assert b"FORGE_DOC_REQUIRED" not in (project / "include/api.hpp").read_bytes()


def test_failed_parse_does_not_apply(project: Path) -> None:
    path = project / "include/api.hpp"
    original = path.read_bytes()
    (project / "include/other.hpp").write_text("class {")
    assert generate(project, "--apply") == 2
    assert path.read_bytes() == original


def test_blocking_placeholders(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    if not shutil.which("doxygen"):
        pytest.skip("Doxygen unavailable")
    assert generate(project, "--apply") == 0
    assert documentation(project, ["include"], "Doxyfile") != 0
    log = capsys.readouterr().out
    assert "include/api.hpp:3: DataStore: @brief" in log
    assert "DataStore::read: @param refresh" in log
    assert "DataStore::read: @return" in log
    assert "DataStore: @tparam T" in log
    for path in (project / "include").glob("*.hpp"):
        path.write_text(path.read_text().replace("FORGE_DOC_REQUIRED", "Reviewed."))
    assert documentation(project, ["include"], "Doxyfile") == 0


def test_existing_tags_and_inline_members(project: Path) -> None:
    """Only augment incomplete comments and never document function locals."""
    path = project / "include/other.hpp"
    path.write_text(
        "namespace util {\n"
        "/** A counter. */\nstruct Counter { int count; int limit; };\n"
        "/// @brief Add values.\n/// @param x Left.\n"
        "int add(int x, int y) { int sum = x+y; return sum; }\n"
        'const char *name = "FORGE_DOC_REQUIRED";\n}\n'
    )
    assert generate(project, "--apply", "--file", "include/other.hpp") == 0
    result = path.read_text()
    assert result.count("@brief Add values.") == 1
    assert result.count("@param x") == 1
    assert result.count("@param y") == 1
    assert "int sum = x+y; return sum;" in result
    assert result.count("@brief Count (int)") == 1
    assert result.count("@brief Limit (int)") == 1
    assert generate(project, "--apply", "--file", "include/other.hpp") == 0
    assert path.read_text() == result


def test_marker_in_literal_is_not_documentation(project: Path) -> None:
    if not shutil.which("doxygen"):
        pytest.skip("Doxygen unavailable")
    (project / "include/api.hpp").write_text(
        "/** Example. */\nstruct Example {\n/** Label. */\n"
        'const char *label = "/// FORGE_DOC_REQUIRED";\n};\n'
    )
    (project / "include/other.hpp").write_text("/** Other. */\nstruct Other {};\n")
    assert documentation(project, ["include"], "Doxyfile") == 0
