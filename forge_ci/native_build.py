"""Configure and build native projects using CMake."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from forge_ci.environment import platform_tool
from forge_ci.native_diagnostics import run_logged
from forge_core.resources import detect


def build_directory(root: Path, settings: dict[str, Any]) -> Path:
    """Validate build settings and return the shared build directory."""
    if settings.keys() - {
        "directory",
        "source_directory",
        "configuration",
        "compiler",
        "jobs",
        "warnings_as_errors",
        "sanitizer",
    }:
        raise ValueError("Unknown native build settings")
    directory = settings.get("directory", "build/forge-ci")
    configuration = settings.get("configuration", "Debug")
    compiler = settings.get("compiler", "default")
    jobs = settings.get("jobs", 8)
    warnings = settings.get("warnings_as_errors", True)
    if not isinstance(directory, str) or not directory or Path(directory).is_absolute():
        raise ValueError("Build directory must be repository-relative")
    target = root / directory
    if target.resolve() != target or target == root or not target.is_relative_to(root):
        raise ValueError("Build directory must be a real subdirectory of the repository")
    if configuration not in ("Debug", "Release", "RelWithDebInfo", "MinSizeRel"):
        raise ValueError("Invalid CMake configuration")
    if compiler not in ("default", "gcc", "clang"):
        raise ValueError("Invalid compiler selection")
    if type(jobs) is not int or jobs < 1 or type(warnings) is not bool:
        raise ValueError("Invalid build jobs or warnings_as_errors")
    sanitizer = settings.get("sanitizer", "none")
    if sanitizer not in ("none", "address", "undefined", "thread", "address,undefined"):
        raise ValueError("Invalid or incompatible sanitizer profile")
    source = source_directory(root, settings)
    if target == source or source.is_relative_to(target):
        raise ValueError("Build directory must not contain the CMake source")
    return target


def source_directory(root: Path, settings: dict[str, Any]) -> Path:
    """Resolve a repository-relative CMake source directory without symlinks."""
    name = settings.get("source_directory", ".")
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError("CMake source directory must be repository-relative")
    source = root / name
    if source.resolve() != source or not source.is_relative_to(root) or not source.is_dir():
        raise ValueError("CMake source directory must be a real repository directory")
    return source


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
    if compiler != "default":
        for language, name in (
            ("C", "gcc" if compiler == "gcc" else "clang"),
            ("CXX", "g++" if compiler == "gcc" else "clang++"),
        ):
            configure.append(f"-DCMAKE_{language}_COMPILER={platform_tool(name) or name}")
    configure.append(f"-DCMAKE_PROJECT_INCLUDE={Path(__file__).with_name('preflight.cmake')}")
    launcher = platform_tool("ccache") or ""
    if clean:
        environment["CCACHE_DISABLE"] = "1"
    for lang in ("C", "CXX"):
        configure.append(f"-DCMAKE_{lang}_COMPILER_LAUNCHER={launcher}")
    environment["CCACHE_COMPILERCHECK"] = "content"
    inputs = (
        "CC",
        "CXX",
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
    context: list[object] = [
        configure,
        platform.machine(),
        tools,
        {k: environment.get(k) for k in inputs},
    ]
    toolchain = environment.get("CMAKE_TOOLCHAIN_FILE")
    if toolchain:
        for directory in (target, source):
            candidate = directory / toolchain
            if candidate.is_file():
                context.append(hashlib.sha256(candidate.read_bytes()).hexdigest())
                break
    for name in (
        "CMakeLists.txt",
        "CMakePresets.json",
        "conan.lock",
        "vcpkg.json",
        "vcpkg-configuration.json",
        "dependencies.lock",
    ):
        if (source / name).is_file():
            context.append([name, hashlib.sha256((source / name).read_bytes()).hexdigest()])
    sdk = environment.get("SDKROOT")
    if sdk and Path(sdk).is_dir():
        context.append(Path(sdk).stat().st_mtime_ns)
        for name in ("SDKSettings.json", "SDKSettings.plist"):
            if (Path(sdk) / name).is_file():
                context.append(hashlib.sha256((Path(sdk) / name).read_bytes()).hexdigest())
    signature = hashlib.sha256(json.dumps(context).encode()).hexdigest()
    stamp = target / ".forge-toolchain"
    if stamp.is_symlink():
        raise ValueError("Unsafe CMake toolchain stamp")
    reason = (
        "explicit clean"
        if clean
        else "no stamp"
        if not stamp.is_file()
        else "inputs changed"
        if stamp.read_text() != signature
        else ""
    )
    workers = detect().workers(jobs, 1024)
    print(
        f"CMake workers={workers} cache={('miss ' + reason) if reason else 'hit'} ccache={bool(launcher and not clean)}",
        file=sys.stderr,
    )
    started = time.monotonic()
    if reason:
        configure.insert(1, "--fresh")
        clean = True
        stamp.unlink(missing_ok=True)
    query = target / ".cmake/api/v1/query/codemodel-v2"
    if query.resolve() != query:
        raise ValueError("Unsafe CMake query path")
    query.parent.mkdir(parents=True, exist_ok=True)
    query.touch(exist_ok=True)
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
    print(f"CMake configure {time.monotonic() - started:.2f}s", file=sys.stderr)
    started = time.monotonic()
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
            str(workers),
        ],
        cwd=root,
        env=environment,
        check=False,
    )
    print(f"CMake build {time.monotonic() - started:.2f}s", file=sys.stderr)
    if not result.returncode and target.is_dir():
        stamp.write_text(signature)
    return result.returncode
