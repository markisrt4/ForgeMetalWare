"""Resolve and observe quality executables without modifying the host."""

import os
import shutil
import subprocess
import sys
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


def tool_versions() -> dict[str, str]:
    """Capture actual executable versions, including native Ruff."""
    commands = {
        "ruff": [ruff_executable()],
        "mypy": [sys.executable, "-I", "-m", "mypy"],
        "pytest": [sys.executable, "-I", "-m", "pytest"],
    }
    versions = {}
    for name, command in commands.items():
        try:
            result = subprocess.run(
                [*command, "--version"], capture_output=True, text=True, check=True, timeout=10
            )
            versions[name] = result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            versions[name] = "unavailable"
    return versions
