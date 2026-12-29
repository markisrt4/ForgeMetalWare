"""Configure and build native projects using CMake."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from forge_ci.environment import platform_tool
from forge_ci.native_diagnostics import run_logged
from forge_ci.native_policy import build_directory, source_directory
from forge_core.resources import detect

__all__ = ["build", "build_directory", "source_directory"]


def build(root: Path, settings: dict[str, Any], *, clean: bool = False) -> int:
    """Run an out-of-source CMake configure and build."""
    target = build_directory(root, settings)
    configuration = settings.get("configuration", "Debug")
    compiler = settings.get("compiler", "default")
    jobs = settings.get("jobs", 8)
    warnings = settings.get("warnings_as_errors", True)
    source = source_directory(root, settings)
    cmake_file = source / "CMakeLists.txt"
    if cmake_file.is_symlink() or not cmake_file.is_file():
        raise ValueError("CMakeLists.txt is required in the source directory")
    cmake = platform_tool("cmake")
    if cmake is None:
        raise ValueError("cmake is required")
    sanitizer = settings.get("sanitizer", "none")
    configure = [
        cmake,
        "-S",
        str(source),
        "-B",
        str(target),
        f"-DCMAKE_BUILD_TYPE={configuration}",
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
        f"-DCMAKE_COMPILE_WARNING_AS_ERROR={'ON' if warnings else 'OFF'}",
    ]
    policy = settings.get("testing", {})
    if policy.get("gtest", "off") != "off":
        configure.extend(
            [
                f"-DFORGE_GTEST={policy['gtest']}",
                f"-DFORGE_GMOCK={'ON' if policy.get('gmock') else 'OFF'}",
                "-DBUILD_TESTING=ON",
            ]
        )
    environment = os.environ.copy()
    environment["PATH"] = os.pathsep.join(
        (str(Path(sys.executable).parent), *os.get_exec_path(environment))
    )
    if sanitizer != "none":
        flags = f"-fsanitize={sanitizer} -fno-omit-frame-pointer -fno-sanitize-recover=all"
        for variable in (
            "CFLAGS",
            "CXXFLAGS",
            "LDFLAGS",
        ):
            environment[variable] = f"{environment.get(variable, '')} {flags}".strip()
    # CMake consumes these defaults only when enabling each language, after
    # a toolchain has had the opportunity to select its own drivers.
    if compiler != "default":
        for variable, name in (
            ("CC", "gcc" if compiler == "gcc" else "clang"),
            ("CXX", "g++" if compiler == "gcc" else "clang++"),
        ):
            environment[variable] = platform_tool(name) or name
    configure.append(f"-DCMAKE_PROJECT_INCLUDE={Path(__file__).with_name('preflight.cmake')}")
    launcher = platform_tool("ccache") or ""
    if clean:
        environment["CCACHE_DISABLE"] = "1"
    for lang in ("C", "CXX"):
        environment[f"CMAKE_{lang}_COMPILER_LAUNCHER"] = launcher
    environment["CCACHE_COMPILERCHECK"] = "content"
    inputs = (
        "CC",
        "CXX",
        "CMAKE_C_COMPILER_LAUNCHER",
        "CMAKE_CXX_COMPILER_LAUNCHER",
        "CFLAGS",
        "CXXFLAGS",
        "LDFLAGS",
        "CMAKE_GENERATOR",
        "CMAKE_TOOLCHAIN_FILE",
        "CMAKE_PREFIX_PATH",
        "SDKROOT",
        "PATH",
    )
    tools = {}
    for name in ("cc", "c++", "gcc", "g++", "clang", "clang++", "cmake", "ccache"):
        tool = platform_tool(name)
        if tool and Path(tool).is_file():
            info = Path(tool).stat()
            tools[tool] = (info.st_size, info.st_mtime_ns, info.st_ino)
    for variable, fallback in (("CC", "cc"), ("CXX", "c++")):
        binary = shutil.which(environment.get(variable, fallback), path=environment["PATH"])
        if binary:
            info = Path(binary).stat()
            tools[binary] = (info.st_size, info.st_mtime_ns, info.st_ino)
    context = [configure, platform.machine(), tools, {k: environment.get(k) for k in inputs}]
    toolchain = environment.get("CMAKE_TOOLCHAIN_FILE")
    if toolchain:
        for directory in (target, source):
            candidate = directory / toolchain
            if candidate.is_file():
                context.append(hashlib.sha256(candidate.read_bytes()).hexdigest())
                break
    signature = hashlib.sha256(json.dumps(context).encode()).hexdigest()
    stamp = target / ".forge-toolchain"
    if stamp.is_symlink():
        raise ValueError("Unsafe CMake toolchain stamp")
    if clean or not stamp.is_file() or stamp.read_text() != signature:
        configure.insert(1, "--fresh")
        clean = True
        stamp.unlink(missing_ok=True)
    if clean:
        # A project that removed enable_testing() must not inherit its old inventory.
        (target / "CTestTestfile.cmake").unlink(missing_ok=True)
    query = target / ".cmake/api/v1/query/codemodel-v2"
    if query.resolve() != query:
        raise ValueError("Unsafe CMake query path")
    query.parent.mkdir(parents=True, exist_ok=True)
    query.touch()
    try:
        result = run_logged(
            subprocess.run,
            configure,
            cwd=root,
            env=environment,
            check=False,
            timeout=180,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("CMake configuration or toolchain probe timed out after 180s") from exc
    if result.returncode:
        if sanitizer != "none":
            raise ValueError(
                f"CMake configuration failed with {sanitizer}. Check compiler and linker output. For missing libclang_rt on Debian/Ubuntu install libclang-rt-<major>-dev matching Clang. On Termux check compiler-rt availability."
            )
        return result.returncode
    result = run_logged(
        subprocess.run,
        [
            cmake,
            "--build",
            str(target),
            "--config",
            configuration,
            *(["--clean-first"] if clean else []),
            "--parallel",
            str(detect().workers(jobs, 1024)),
        ],
        cwd=root,
        env=environment,
        check=False,
    )
    if not result.returncode and target.is_dir():
        stamp.write_text(signature)
    return result.returncode
