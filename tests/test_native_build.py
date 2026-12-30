"""Test native build configuration and real compilation when tools exist."""

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci.native_build import build


@pytest.mark.parametrize(
    "settings",
    [
        {"directory": "../outside"},
        {"directory": "."},
        {"jobs": 0},
        {"jobs": True},
        {"memory_mib": False},
        {"memory_mib": 0},
        {"compiler": "unknown"},
        {"configuration": "unknown"},
        {"warnings_as_errors": "yes"},
        {"unknown": True},
    ],
)
def test_invalid_settings(tmp_path: Path, settings: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        build(tmp_path, settings)


def test_configure_failure(tmp_path: Path) -> None:
    (tmp_path / "CMakeLists.txt").touch()
    with (
        patch("forge_ci.native_build.platform_tool", return_value="/usr/bin/cmake"),
        patch("forge_ci.native_build.subprocess.run") as run,
    ):
        run.return_value.returncode = 2
        assert build(tmp_path, {}) == 2
        assert run.call_count == 1


@pytest.mark.parametrize("language,extension", [("C", "c"), ("CXX", "cpp")])
def test_real_build(tmp_path: Path, language: str, extension: str) -> None:
    if not shutil.which("cmake") or not shutil.which("make"):
        pytest.skip("CMake and Make are required")
    if not shutil.which("cc" if language == "C" else "c++"):
        pytest.skip("Native compiler unavailable")
    (tmp_path / "CMakeLists.txt").write_text(
        f"cmake_minimum_required(VERSION 3.24)\n"
        f"project(example LANGUAGES {language})\n"
        f"add_executable(example main.{extension})\n"
    )
    (tmp_path / f"main.{extension}").write_text("int main(void) { return 0; }\n")
    assert build(tmp_path, {}) == 0
    assert (tmp_path / "build/forge-ci/compile_commands.json").is_file()


def test_sanitizer_cache_isolation(tmp_path: Path) -> None:
    if not all(shutil.which(tool) for tool in ("cmake", "make", "gcc", "g++")):
        pytest.skip("Native toolchain unavailable")
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.24)\n"
        "project(example LANGUAGES C)\n"
        "add_executable(example main.c)\n"
    )
    (tmp_path / "main.c").write_text("int main(void) { return 0; }\n")
    database = tmp_path / "build/forge-ci/compile_commands.json"
    assert build(tmp_path, {"compiler": "gcc", "sanitizer": "undefined"}) == 0
    assert "-fsanitize=undefined" in json.loads(database.read_text())[0]["command"]
    assert build(tmp_path, {"compiler": "gcc", "sanitizer": "none"}) == 0
    assert "-fsanitize=" not in json.loads(database.read_text())[0]["command"]


@pytest.mark.parametrize("sanitizer", ["address", "thread", "address,undefined"])
def test_sanitizer_build(tmp_path: Path, sanitizer: str) -> None:
    if not all(shutil.which(tool) for tool in ("cmake", "make", "gcc", "g++")):
        pytest.skip("Native toolchain unavailable")
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.24)\n"
        "project(example LANGUAGES C CXX)\n"
        "add_executable(example main.cpp helper.c)\n"
    )
    (tmp_path / "main.cpp").write_text(
        'extern "C" int helper(void);\nint main() { return helper(); }\n'
    )
    (tmp_path / "helper.c").write_text("int helper(void) { return 0; }\n")
    with patch.dict("os.environ", {"CFLAGS": "-DFORGE_C=1", "CXXFLAGS": "-DFORGE_CPP=1"}):
        assert build(tmp_path, {"compiler": "gcc", "sanitizer": sanitizer}) == 0
    database = tmp_path / "build/forge-ci/compile_commands.json"
    commands = json.loads(database.read_text())
    assert len(commands) == 2
    assert all(f"-fsanitize={sanitizer}" in entry["command"] for entry in commands)
    assert any("-DFORGE_C=1" in entry["command"] for entry in commands)
    assert any("-DFORGE_CPP=1" in entry["command"] for entry in commands)


@pytest.mark.parametrize("name", ["../outside", "/outside", "", 42, "missing"])
def test_invalid_source_directory(tmp_path: Path, name: object) -> None:
    with pytest.raises(ValueError):
        build(tmp_path, {"source_directory": name})


def test_symlink_source_directory(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "alias").symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError):
        build(tmp_path, {"source_directory": "alias"})


def test_nested_source_directory(tmp_path: Path) -> None:
    source = tmp_path / "apps" / "native"
    source.mkdir(parents=True)
    (source / "CMakeLists.txt").touch()
    with (
        patch("forge_ci.native_build.platform_tool", return_value="/usr/bin/cmake"),
        patch("forge_ci.native_build.subprocess.run") as run,
    ):
        run.return_value.returncode = 0
        assert build(tmp_path, {"source_directory": "apps/native"}) == 0
        configure = run.call_args_list[0].args[0]
        assert configure[configure.index("-S") + 1] == str(source)
        assert configure[configure.index("-B") + 1] == str(tmp_path / "build/forge-ci")


def test_build_directory_cannot_contain_source(tmp_path: Path) -> None:
    source = tmp_path / "apps" / "native"
    source.mkdir(parents=True)
    with pytest.raises(ValueError):
        build(tmp_path, {"source_directory": "apps/native", "directory": "apps"})


def test_probe_timeout(tmp_path: Path) -> None:
    """Fail before the build when CMake cannot finish its checks."""
    import subprocess

    (tmp_path / "CMakeLists.txt").touch()
    with (
        patch("forge_ci.native_build.platform_tool", return_value="cmake"),
        patch(
            "forge_ci.native_build.run_logged",
            side_effect=subprocess.TimeoutExpired("cmake", 180),
        ) as run,
        pytest.raises(ValueError, match="timed out"),
    ):
        build(tmp_path, {})
    assert run.call_count == 1


def test_default_toolchain_probe(tmp_path: Path) -> None:
    """Leave driver choice with CMake and preserve environment flags."""
    import os

    (tmp_path / "CMakeLists.txt").touch()
    with (
        patch.dict(os.environ, {"CFLAGS": "-g"}),
        patch("forge_ci.native_build.platform_tool", return_value="cmake"),
        patch("forge_ci.native_build.run_logged") as run,
    ):
        run.return_value.returncode = 0
        assert build(tmp_path, {"sanitizer": "undefined"}) == 0
    configure = run.call_args_list[0]
    assert not any("_COMPILER=" in flag for flag in configure.args[1])
    assert any(flag.endswith("preflight.cmake") for flag in configure.args[1])
    assert configure.kwargs["env"]["CFLAGS"].startswith("-g -fsanitize=undefined")


@pytest.mark.parametrize("languages", ["C", "CXX", "C CXX"])
def test_compiler_initialization(
    tmp_path: Path, languages: str, capfd: pytest.CaptureFixture[str]
) -> None:
    """Let CMake activate only the drivers requested by the project."""
    drivers = {"C": "gcc", "CXX": "g++"}
    enabled = languages.split()
    if not all(shutil.which(tool) for tool in ("cmake", "make", *(drivers[k] for k in enabled))):
        pytest.skip("Native compiler toolchain unavailable")
    sources = ["sample.c" if lang == "C" else "sample.cpp" for lang in enabled]
    for name in sources:
        (tmp_path / name).write_text("int sample(void) { return 0; }\n")
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.24)\n"
        f"set(languages {languages})\n"
        "project(sample LANGUAGES ${languages})\n"
        f"add_library(sample OBJECT {' '.join(sources)})\n"
    )
    assert build(tmp_path, {"compiler": "gcc"}) == 0
    assert "Manually-specified variables were not used" not in capfd.readouterr().err
    cache = (tmp_path / "build/forge-ci/CMakeCache.txt").read_text()
    for language in drivers:
        assert (f"CMAKE_{language}_COMPILER:" in cache) == (language in enabled)
        if language not in enabled:
            assert f"CMAKE_{language}_COMPILER_LAUNCHER:" not in cache


def test_compiler_and_launcher_cache_inputs(tmp_path: Path) -> None:
    """Reuse unchanged configurations and invalidate on driver or launcher changes."""
    (tmp_path / "CMakeLists.txt").touch()
    tools = {"cmake": "cmake", "ccache": "/tools/ccache", "clang": "/tools/clang"}
    with (
        patch.dict("os.environ", {"CC": "local-cc", "CXX": "local-cxx"}),
        patch("forge_ci.native_build.platform_tool", side_effect=tools.get),
        patch("forge_ci.native_build.run_logged") as run,
    ):
        run.return_value.returncode = 0
        for compiler, fresh in (("default", True), ("clang", True), ("clang", False)):
            assert build(tmp_path, {"compiler": compiler}) == 0
            configure = run.call_args_list[-2]
            argv = configure.args[1]
            assert ("--fresh" in argv) == fresh
            assert not any("_COMPILER" in arg for arg in argv)
            assert "--no-warn-unused-cli" not in argv
            env = configure.kwargs["env"]
            assert env["CC"] == ("local-cc" if compiler == "default" else "/tools/clang")
            assert env["CXX"] == ("local-cxx" if compiler == "default" else "clang++")
            for language in ("C", "CXX"):
                assert env[f"CMAKE_{language}_COMPILER_LAUNCHER"] == "/tools/ccache"
        for name, fresh in (
            ("CMakeLists.txt", False),
            ("CMakePresets.json", False),
            ("conan.lock", True),
            ("vcpkg.json", True),
            ("dependencies.lock", True),
        ):
            (tmp_path / name).write_text("{}" if name.endswith("json") else "# changed")
            assert build(tmp_path, {"compiler": "clang"}) == 0
            assert ("--fresh" in run.call_args_list[-2].args[1]) == fresh
            assert ("--clean-first" in run.call_args_list[-1].args[1]) == fresh
        sdk = tmp_path / "sdk"
        sdk.mkdir()
        with patch.dict("os.environ", {"SDKROOT": str(sdk)}):
            for value, fresh in (("v1", True), ("v1", False), ("v2", True)):
                (sdk / "SDKSettings.json").write_text(value)
                assert build(tmp_path, {"compiler": "clang"}) == 0
                assert ("--fresh" in run.call_args_list[-2].args[1]) == fresh
        tools.pop("ccache")
        assert build(tmp_path, {"compiler": "clang"}) == 0
        configure = run.call_args_list[-2]
        assert "--fresh" in configure.args[1]
        assert configure.kwargs["env"]["CMAKE_CXX_COMPILER_LAUNCHER"] == ""


def test_ninja_requires_regeneration_rule(tmp_path: Path) -> None:
    from forge_ci.native_build import _can_regenerate

    for name in ("CMakeCache.txt", "compile_commands.json", "build.ninja"):
        (tmp_path / name).touch()
    (tmp_path / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=Ninja")
    assert not _can_regenerate(tmp_path)
    (tmp_path / "build.ninja").write_text("build build.ninja: RERUN_CMAKE | CMakeLists.txt")
    assert _can_regenerate(tmp_path)


def test_make_requires_regeneration_inputs(tmp_path: Path) -> None:
    from forge_ci.native_build import _can_regenerate

    (tmp_path / "CMakeCache.txt").write_text("CMAKE_GENERATOR:INTERNAL=Unix Makefiles")
    (tmp_path / "compile_commands.json").touch()
    (tmp_path / "Makefile").write_text(
        "all: cmake_check_build_system\ncmake_check_build_system:\n"
        "\t$(CMAKE_COMMAND) -S. -B. --check-build-system CMakeFiles/Makefile.cmake 0\n"
    )
    assert not _can_regenerate(tmp_path)
    (tmp_path / "CMakeFiles").mkdir()
    (tmp_path / "CMakeFiles/Makefile.cmake").touch()
    assert _can_regenerate(tmp_path)
