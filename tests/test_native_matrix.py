"""Test native matrix expansion and sanitizer builds."""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci.native_build import build
from forge_ci.native_matrix import expand, run
from forge_ci.native_quality import test_native as run_tests


def test_matrix_paths(tmp_path: Path) -> None:
    variants = expand(
        tmp_path,
        {},
        {
            "compilers": ["gcc", "clang"],
            "configurations": ["Debug", "Release"],
            "sanitizers": ["none", "undefined"],
        },
    )
    assert len(variants) == 8
    assert len({variant["directory"] for variant in variants}) == 8


@pytest.mark.parametrize(
    "matrix",
    [
        {"compilers": []},
        {"compilers": ["gcc", "gcc"]},
        {"compilers": ["../gcc"]},
        {"sanitizers": ["address,thread"]},
        {"unknown": ["none"]},
    ],
)
def test_invalid_matrix(tmp_path: Path, matrix: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        expand(tmp_path, {}, matrix)


def test_matrix_continues_after_failure(tmp_path: Path) -> None:
    variants = expand(tmp_path, {}, {"compilers": ["gcc", "clang"]})
    with (
        patch("forge_ci.native_matrix._equivalent_termux_compilers", return_value=False),
        patch("forge_ci.native_matrix.build", side_effect=[1, 0]) as compile_project,
    ):
        assert run(tmp_path, ["src"], variants, "build") == 1
        assert compile_project.call_count == 2


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_real_ubsan(tmp_path: Path, compiler: str) -> None:
    cxx = "g++" if compiler == "gcc" else "clang++"
    if not all(shutil.which(tool) for tool in ("cmake", "ctest", "make", compiler, cxx)):
        pytest.skip("Native compiler toolchain unavailable")
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.24)\n"
        "project(example LANGUAGES C)\n"
        "enable_testing()\n"
        "add_executable(example main.c)\n"
        "add_test(NAME example COMMAND example)\n"
    )
    (tmp_path / "main.c").write_text("int main(void) { volatile int zero = 0; return 1 / zero; }\n")
    settings = {"compiler": compiler, "sanitizer": "undefined"}
    assert build(tmp_path, settings) == 0
    assert run_tests(tmp_path, settings) != 0
    report = tmp_path / "build/forge-ci/forge-ci-tests.xml"
    assert "runtime error" in report.read_text()


@pytest.mark.parametrize("action,stage", [("test", "test_native"), ("types", "analyze")])
def test_standalone_native_stage_builds_first(tmp_path: Path, action: str, stage: str) -> None:
    with (
        patch("forge_ci.native_matrix.build", return_value=0) as compile_project,
        patch(f"forge_ci.native_matrix.{stage}", return_value=0) as execute,
    ):
        assert run(tmp_path, ["src"], [{}], action) == 0
        compile_project.assert_called_once_with(tmp_path, {})
        execute.assert_called_once()
