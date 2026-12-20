"""Smoke-test native CMake acceleration without custom compiler wrappers."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("mode", ["baseline", "ccache", "pch"])
def test_cmake_acceleration(tmp_path: Path, mode: str) -> None:
    cmake = shutil.which("cmake")
    clang = shutil.which("clang++")
    if not cmake or not clang:
        pytest.skip("CMake and Clang required")
    options = [f"-DCMAKE_CXX_COMPILER={clang}"]
    if mode == "ccache":
        launcher = shutil.which("ccache")
        if not launcher:
            pytest.skip("ccache unavailable")
        options.append(f"-DCMAKE_CXX_COMPILER_LAUNCHER={launcher}")
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\n"
        "project(acceleration LANGUAGES CXX)\n"
        "add_executable(example main.cpp)\n"
        + ("target_precompile_headers(example PRIVATE <vector>)\n" if mode == "pch" else "")
    )
    (tmp_path / "main.cpp").write_text(
        "#include <vector>\nint main() { return std::vector<int>{0}.front(); }\n"
    )
    build = tmp_path / "build"
    subprocess.run([cmake, "-S", str(tmp_path), "-B", str(build), *options], check=True)
    subprocess.run([cmake, "--build", str(build)], check=True)
    subprocess.run([str(build / "example")], check=True)
    subprocess.run([cmake, "--build", str(build), "--clean-first"], check=True)
    subprocess.run([str(build / "example")], check=True)
