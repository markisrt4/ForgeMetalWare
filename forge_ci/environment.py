"""Create and locate repository-specific quality environments."""

from __future__ import annotations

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


def quality_python(root: Path) -> Path:
    """Return the interpreter path without resolving its virtualenv symlink."""
    directory = root / ".venv-quality"
    if directory.is_symlink():
        raise ValueError("Quality environment must not be a symlink")
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def provision(root: Path) -> Path:
    """Create an isolated environment without replacing an existing one."""
    interpreter = quality_python(root)
    directory = root / ".venv-quality"
    if directory.exists():
        if not (directory / "pyvenv.cfg").is_file() or not interpreter.is_file():
            raise ValueError("Existing quality environment is incomplete")
    else:
        subprocess.run([sys.executable, "-m", "venv", str(directory)], check=True)
    return interpreter


def in_host_runtime() -> bool:
    """Identify the dedicated host runtime, not a project environment."""
    return (
        Path(sys.prefix).resolve()
        == (Path.home() / ".local/share/forge-ci/runtime").resolve()
    )


def selected_python(root: Path) -> Path | None:
    """Select an existing project environment without creating or modifying it."""
    override = os.environ.get("FORGE_CI_PYTHON")
    if override:
        interpreter = Path(override).expanduser().absolute()
        if not interpreter.is_file():
            raise ValueError("FORGE_CI_PYTHON must identify an existing interpreter")
        return interpreter
    quality = quality_python(root)
    if quality.parent.parent.exists():
        if (
            not (quality.parent.parent / "pyvenv.cfg").is_file()
            or not quality.is_file()
        ):
            raise ValueError("Existing quality environment is incomplete")
        return quality
    if sys.prefix != sys.base_prefix and not in_host_runtime():
        return Path(sys.executable)
    directory = root / ".venv"
    interpreter = directory / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    if (directory / "pyvenv.cfg").is_file() and interpreter.is_file():
        return interpreter
    return None


def activated_environment(interpreter: Path) -> dict[str, str]:
    """Build a subprocess environment consistent with the selected interpreter."""
    environment = os.environ.copy()
    directory = interpreter.parent
    environment["PATH"] = os.pathsep.join(
        (str(directory), environment.get("PATH", os.defpath))
    )
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)
    environment.pop("VIRTUAL_ENV", None)
    if (directory.parent / "pyvenv.cfg").is_file():
        environment["VIRTUAL_ENV"] = str(directory.parent)
    return environment
