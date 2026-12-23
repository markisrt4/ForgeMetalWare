"""Resolve and observe quality executables without modifying the host."""

import os
import shutil
import subprocess
import sys
from functools import lru_cache
from importlib import metadata
from pathlib import Path


def is_termux() -> bool:
    """Identify Android and Termux environments with platform-managed tools."""
    return (
        sys.platform == "android"
        or bool(os.environ.get("TERMUX_VERSION"))
        or os.environ.get("PREFIX", "").endswith("/com.termux/files/usr")
    )


def platform_tool(name: str) -> str | None:
    """Prefer the selected environment for tools also supplied by the platform."""
    directory = Path(sys.executable).parent
    candidates: tuple[str, ...] = (name,)
    if name in {"clang", "clang++", "clang-format", "clang-tidy"}:
        candidates = (f"{name}-18", name)
    for candidate in candidates:
        tool = shutil.which(candidate, path=str(directory)) or shutil.which(candidate)
        if tool is not None:
            return os.path.abspath(tool)
    return None


def ruff_executable() -> str:
    """Use the selected environment's Ruff, with a Termux package fallback."""
    name = "ruff.exe" if os.name == "nt" else "ruff"
    if is_termux():
        prefix = os.environ.get("PREFIX")
        if prefix:
            return str(Path(prefix).absolute() / "bin" / name)
        tool = platform_tool(name)
        if tool is not None:
            return tool
    return str(Path(sys.executable).with_name(name).absolute())


@lru_cache(maxsize=8)
def native_version(path: str, identity: tuple[int, ...]) -> str:
    """Reuse an executable observation only while its file identity is unchanged."""
    try:
        result = subprocess.run(
            [path, "--version"], capture_output=True, text=True, check=True, timeout=10
        )
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def tool_versions() -> dict[str, str]:
    """Observe native Ruff and installed centrally managed distribution versions."""
    path = ruff_executable()
    try:
        stat = Path(path).stat()
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        ruff = native_version(path, identity)
    except OSError:
        ruff = "unavailable"
    versions = {"ruff": ruff}
    for name in ("mypy", "pytest"):
        try:
            versions[name] = f"{name} {metadata.version(name)}"
        except metadata.PackageNotFoundError:
            versions[name] = "unavailable"
    return versions
