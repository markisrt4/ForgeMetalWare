"""Fingerprint Smart analysis using Clang's resolved include graph."""

import hashlib
import json
import os
import shlex
import subprocess
import sysconfig
from pathlib import Path

from forge_ci.environment import platform_tool
from forge_ci.optimize_compile_db import Commands, command_index, compilation_context


class Snapshot(dict[Path, bytes]):
    """Share content only within one side of an analysis run."""

    commands: Commands | None = None


def tidy_key(database: Path, source: Path, tidy: str, hashes: Snapshot) -> str | None:
    """Fall back to live analysis for unsupported commands or unresolved dependencies."""
    try:
        if hashes.commands is None:
            data = database.read_bytes()
            hashes.commands = command_index(json.loads(data))
            hashes[database] = hashlib.sha256(data).digest()
        directory, flags = compilation_context(database, source, hashes.commands)
        clang = platform_tool("clang" if source.suffix == ".c" else "clang++")
        if not clang:
            return None
        dependencies = subprocess.check_output(
            [clang, *flags, "-M", "-MT", "unit", str(source)],
            cwd=directory,
            stderr=subprocess.DEVNULL,
            timeout=30,
            text=True,
        )
        if not dependencies.startswith("unit:") or "$" in dependencies:
            return None
        files = [directory / name for name in shlex.split(dependencies[5:].replace("\\\n", ""))]
        files.extend([source, database, Path(tidy), Path(clang), Path(__file__)])
        files.extend(parent / ".clang-tidy" for parent in source.parents)
        cmake = database.parent / "CMakeCache.txt"
        files.extend([cmake, database.parent / ".forge-toolchain"])
        for line in cmake.read_text().splitlines():
            if line.startswith(("CMAKE_C_COMPILER:", "CMAKE_CXX_COMPILER:")):
                files.append(Path(line.partition("=")[2]))
        relevant = (
            "PATH",
            "CPATH",
            "C_INCLUDE_PATH",
            "CPLUS_INCLUDE_PATH",
            "SDKROOT",
            "CFLAGS",
            "CXXFLAGS",
            "LD_LIBRARY_PATH",
            "LANG",
            "LC_ALL",
            "CLANG_CONFIG_FILE",
        )
        context = [
            sysconfig.get_platform(),
            sysconfig.get_config_var("SOABI"),
            {name: os.environ.get(name) for name in relevant},
        ]
        key = hashlib.sha256(json.dumps(context).encode())
        for path in files:
            key.update(os.fsencode(path) + b"\0")
            if path.name == ".clang-tidy" and not path.exists():
                continue
            if path not in hashes:
                if path.stat().st_size <= 65536:
                    hashes[path] = hashlib.sha256(path.read_bytes()).digest()
                else:
                    with path.open("rb") as stream:
                        hashes[path] = hashlib.file_digest(stream, "sha256").digest()
            key.update(hashes[path])
        return key.hexdigest()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None
