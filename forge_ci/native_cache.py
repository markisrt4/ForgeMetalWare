"""Fingerprint Smart analysis using Clang's resolved include graph."""

import hashlib
import json
import os
import shlex
import subprocess
import sysconfig
from pathlib import Path

from forge_ci.environment import platform_tool
from forge_ci.optimize_compile_db import compilation_context


def tidy_key(database: Path, source: Path, tidy: str, hashes: dict[Path, bytes]) -> str | None:
    """Fall back to live analysis for unsupported commands or unresolved dependencies."""
    try:
        directory, flags = compilation_context(database, source)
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
        files.extend([database.parent / "CMakeCache.txt", database.parent / ".forge-toolchain"])
        context = [sysconfig.get_platform(), sysconfig.get_config_var("SOABI"), sorted(os.environ.items())]
        key = hashlib.sha256(json.dumps(context).encode())
        for path in files:
            key.update(os.fsencode(path) + b"\0")
            if path.name == ".clang-tidy" and not path.exists():
                continue
            if path not in hashes:
                with path.open("rb") as stream:
                    hashes[path] = hashlib.file_digest(stream, "sha256").digest()
            key.update(hashes[path])
        return key.hexdigest()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None
