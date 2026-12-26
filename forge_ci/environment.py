"""Create and locate repository-specific quality environments."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from forge_core.toolchain import is_termux, platform_tool, ruff_executable

__all__ = [
    "activated_environment",
    "in_host_runtime",
    "is_termux",
    "platform_tool",
    "provision",
    "quality_python",
    "ruff_executable",
    "selected_python",
]


def quality_python(root: Path) -> Path:
    """Return the interpreter path without resolving its virtualenv symlink."""
    directory = root / ".venv-quality"
    if directory.is_symlink():
        raise ValueError("Quality environment must not be a symlink")
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def check_environment_path(interpreter: Path) -> None:
    """Reject incomplete or relocated virtual environments before execution."""
    directory = interpreter.parent.parent
    config = directory / "pyvenv.cfg"
    if not config.is_file() or not interpreter.is_file():
        raise ValueError("Existing quality environment is incomplete; rebuild with setup")
    for line in config.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if (
            key.strip() == "command"
            and " -m venv " in value
            and not value.rstrip().endswith(" " + str(directory.resolve()))
        ):
            raise ValueError("Quality environment relocated; rebuild with setup")

    activation = interpreter.parent / "activate"
    if activation.is_file():
        for line in activation.read_text(encoding="utf-8").splitlines():
            assignment = line.strip().removeprefix("export ")
            if assignment.startswith("VIRTUAL_ENV="):
                values = shlex.split(assignment.partition("=")[2])
                if (
                    len(values) == 1
                    and Path(values[0]).is_absolute()
                    and Path(values[0]).resolve() != directory.resolve()
                ):
                    raise ValueError("Quality activation path is stale; rebuild with setup")
    for name in ("forge-ci", "pip", "pytest", "mypy"):
        launcher = interpreter.parent / name
        if not launcher.is_file():
            continue
        with launcher.open("rb") as stream:
            header = stream.readline(4096).decode("utf-8", errors="replace").strip()
        if not header.startswith("#!"):
            continue
        target = Path(header[2:].strip())
        if (
            target.is_absolute()
            and target.name.startswith("python")
            and target.parent.resolve() != interpreter.parent.resolve()
        ):
            raise ValueError(f"Quality launcher {name} is stale; rebuild with setup")


def provision(root: Path) -> Path:
    """Create an isolated environment without replacing an existing one."""
    interpreter = quality_python(root)
    directory = root / ".venv-quality"
    if directory.exists():
        check_environment_path(interpreter)
    else:
        subprocess.run([sys.executable, "-m", "venv", str(directory)], check=True)
    return interpreter


def in_host_runtime() -> bool:
    """Identify the dedicated host runtime, not a project environment."""
    return Path(sys.prefix).resolve() == (Path.home() / ".local/share/forge-ci/runtime").resolve()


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
        check_environment_path(quality)
        return quality
    directory = root / ".venv"
    interpreter = directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if directory.exists() or directory.is_symlink():
        if directory.is_symlink():
            raise ValueError("Project environment must not be a symlink")
        check_environment_path(interpreter)
        return interpreter
    if (
        sys.prefix != sys.base_prefix
        and not in_host_runtime()
        and Path(sys.prefix).resolve().is_relative_to(root.resolve())
    ):
        interpreter = Path(sys.executable)
        check_environment_path(interpreter)
        return interpreter
    return None


def verify_interpreter(interpreter: Path, *, hosted: bool = False) -> None:
    """Verify isolated interpreter identity and required engine imports."""
    result = subprocess.run(
        [
            str(interpreter),
            "-I",
            "-c",
            (
                "import json, sys, sysconfig; import forge_ci.cli, forge_ci_engine.telemetry, "
                "forge_release; print(json.dumps([sys.prefix, sys.base_prefix, "
                "sys._base_executable, list(sys.version_info[:2]), "
                "sysconfig.get_config_var('SOABI')]))"
            ),
        ],
        env=activated_environment(interpreter),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if result.returncode:
        raise ValueError("Quality interpreter or engine imports failed; run repository bootstrap")
    prefix, base, executable, version, abi = json.loads(result.stdout)
    if prefix == base and not hosted:
        raise ValueError("Dedicated quality environment required; run repository bootstrap")
    if prefix != base:
        if Path(prefix).resolve() != interpreter.parent.parent.resolve():
            raise ValueError("Quality interpreter prefix mismatch; run repository bootstrap")
        check_environment_path(interpreter)
        base_result = subprocess.run(
            [
                executable,
                "-I",
                "-c",
                (
                    "import json, sys, sysconfig; print(json.dumps("
                    "[list(sys.version_info[:2]), sysconfig.get_config_var('SOABI')]))"
                ),
            ],
            env=activated_environment(Path(executable)),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if base_result.returncode or json.loads(base_result.stdout) != [version, abi]:
            raise ValueError("Quality Python ABI mismatch; rebuild with repository bootstrap")


def activated_environment(interpreter: Path) -> dict[str, str]:
    """Build a subprocess environment consistent with the selected interpreter."""
    environment = os.environ.copy()
    directory = interpreter.parent
    environment["PATH"] = os.pathsep.join((str(directory), environment.get("PATH", os.defpath)))
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)
    environment.pop("VIRTUAL_ENV", None)
    if (directory.parent / "pyvenv.cfg").is_file():
        environment["VIRTUAL_ENV"] = str(directory.parent)
    return environment
