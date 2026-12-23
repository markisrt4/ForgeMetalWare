"""Exercise mixed-language quality dispatch through the public CLI."""

import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci.cli import main, publish_native_corrections


@pytest.mark.parametrize("python_status,native_status", [(0, 0), (1, 0), (0, 1)])
def test_mixed_check(tmp_path: Path, python_status: int, native_status: int) -> None:
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "mixed"\n[native]\nsource_roots = ["src"]\n'
    )
    with (
        patch.object(sys, "argv", ["forge-ci", "--repo", str(tmp_path), "check"]),
        patch("forge_ci.cli.main", side_effect=[python_status, native_status]) as dispatch,
    ):
        assert main() == int(bool(python_status or native_status))
        assert dispatch.call_count == 2
        python_config = dispatch.call_args_list[0].kwargs["_config"]
        native_config = dispatch.call_args_list[1].kwargs["_config"]
        assert python_config["language"] == "python"
        assert "native" not in python_config
        assert native_config["language"] == "cpp"
        assert native_config["native"]["source_roots"] == ["src"]


def test_mixed_fail_fast(tmp_path: Path) -> None:
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "mixed"\n[native]\nsource_roots = ["src"]\n'
    )
    with (
        patch.object(sys, "argv", ["forge-ci", "--repo", str(tmp_path), "--fail-fast", "check"]),
        patch("forge_ci.cli.main", return_value=1) as dispatch,
    ):
        assert main() == 1
        assert dispatch.call_count == 1


@pytest.mark.parametrize("language", ["c", "cpp", "mixed"])
def test_real_cli_validation(tmp_path: Path, language: str) -> None:
    for tool in ("cmake", "ctest", "clang-format", "clang-tidy", "ruff"):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} unavailable")
    source = tmp_path / "src"
    source.mkdir()
    extension = "c" if language == "c" else "cpp"
    filename = f"main.{extension}"
    (source / filename).write_text("int main() { return 0; }\n")
    (tmp_path / ".clang-format").write_text("BasedOnStyle: LLVM\n")
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.24)\n"
        f"project(fixture LANGUAGES {'C' if language == 'c' else 'CXX'})\n"
        f"add_executable(fixture src/{filename})\n"
        "enable_testing()\nadd_test(NAME fixture COMMAND fixture)\n"
    )
    config = f'schema_version = 1\nlanguage = "{language}"\n'
    if language == "mixed":
        config += '[quality]\nstages = ["check", "test"]\n'
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "fixture"\nversion = "0.1.0"\n')
        (tmp_path / "test_fixture.py").write_text("def test_fixture():\n    assert 1 + 1 == 2\n")
    config += '[native]\nsource_roots = ["src"]\n'
    (tmp_path / "forge-ci.toml").write_text(config)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    command = [
        sys.executable,
        "-c",
        "from forge_ci.cli import main; raise SystemExit(main())",
        "--repo",
        str(tmp_path),
        "validate",
    ]
    result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    (source / filename).write_text("int main() { return 1; }\n")
    result = subprocess.run(command, check=False, capture_output=True, text=True, timeout=180)
    assert result.returncode != 0, result.stdout + result.stderr


@pytest.mark.parametrize("language", ["c", "cpp", "mixed"])
@pytest.mark.parametrize("failure", ["none", "format", "validate"])
def test_native_publication(tmp_path: Path, language: str, failure: str) -> None:
    config = {
        "schema_version": 1,
        "language": language,
        "native": {"source_roots": ["src"]},
    }
    original = sys.argv

    def dispatch(**kwargs: object) -> int:
        action = sys.argv[-1]
        if action == "fix":
            publication.capture()
        return int(action == failure)

    with (
        patch("forge_ci.native_publication.Publication") as factory,
        patch("forge_ci.cli.main", side_effect=dispatch),
    ):
        publication = factory.return_value
        publication.finish.return_value = 0
        result = publish_native_corrections(tmp_path, config, include_existing=False)
        assert result == int(failure != "none")
        assert sys.argv is original
        assert publication.finish.call_count == int(failure == "none")
        assert publication.capture.call_count == int(failure != "format")


@pytest.mark.parametrize(
    "arguments",
    [
        ["test", "--suite", "unit"],
        ["test", "--", "tests/test_fixture.py"],
        ["check", "--", "src"],
        ["docs"],
        ["docs-build"],
    ],
)
def test_mixed_python_selection(tmp_path: Path, arguments: list[str]) -> None:
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "mixed"\n[native]\nsource_roots = ["src"]\n'
    )
    with (
        patch.object(sys, "argv", ["forge-ci", "--repo", str(tmp_path), *arguments]),
        patch("forge_ci.cli.main", return_value=0) as dispatch,
    ):
        assert main() == 0
        dispatch.assert_called_once()
        assert dispatch.call_args.kwargs["_config"]["language"] == "python"
