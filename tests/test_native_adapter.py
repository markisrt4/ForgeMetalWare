"""Test native formatting without requiring a compiler or clang-format."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci.native_adapter import format_sources, sources


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """Create a repository with tracked and generated native files."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/main.cpp").write_text("int main() {}\n")
    (tmp_path / "src/generated.cpp").write_text("int generated;\n")
    (tmp_path / ".clang-format").write_text("BasedOnStyle: LLVM\n")
    subprocess.run(["git", "add", "src/main.cpp", ".clang-format"], cwd=tmp_path, check=True)
    return tmp_path


def test_tracked_sources(repository: Path) -> None:
    assert sources(repository, ["src"]) == [repository / "src/main.cpp"]


@pytest.mark.parametrize("roots", [[], ["../"], ["/"], ["missing"]])
def test_invalid_roots(repository: Path, roots: list[str]) -> None:
    with pytest.raises(ValueError):
        sources(repository, roots)


def test_symlink_rejected(repository: Path) -> None:
    source = repository / "src/main.cpp"
    source.unlink()
    source.symlink_to(repository / "src/generated.cpp")
    with pytest.raises(ValueError, match="Unsafe"):
        sources(repository, ["src"])


@pytest.mark.parametrize("fix", [False, True])
def test_format_command(repository: Path, fix: bool) -> None:
    with (
        patch(
            "forge_ci.native_adapter.sources",
            return_value=[repository / "src/main.cpp"],
        ),
        patch(
            "forge_ci.native_adapter.platform_tool",
            return_value="/usr/bin/clang-format",
        ),
        patch("forge_ci.native_adapter.subprocess.run") as run,
    ):
        run.return_value.returncode = 0
        assert format_sources(repository, ["src"], fix=fix) == 0
        command = run.call_args.args[0]
        assert ("-i" in command) is fix
        assert ("--dry-run" in command) is not fix
        assert ("--Werror" in command) is not fix


@pytest.mark.parametrize("code, expected", [(0, 3), (1, 1), (3, 1), (-9, 1)])
def test_advisory_formatting(repository: Path, code: int, expected: int) -> None:
    """A tool failure can never masquerade as completed replacement suggestions."""
    report = b'<replacements incomplete_format="false"><replacement/></replacements>'
    with (
        patch("forge_ci.native_adapter.sources", return_value=[repository / "src/main.cpp"]),
        patch("forge_ci.native_adapter.platform_tool", return_value="clang-format"),
        patch("forge_ci.native_adapter.run_owned") as run,
    ):
        run.return_value = subprocess.CompletedProcess([], code, report, b"")
        assert format_sources(repository, ["src"], advisory=True) == expected
