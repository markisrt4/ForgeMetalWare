"""Create and locate repository-specific quality environments."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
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
    if directory.is_symlink():
        raise ValueError("Quality environment must not be a symlink")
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
    return _host_prefix(Path(sys.prefix))


def _host_prefix(prefix: Path) -> bool:
    resolved = prefix.resolve()
    runtime = os.environ.get("FORGE_RUNTIME")
    return resolved == (Path.home() / ".local/share/forge-ci/runtime").resolve() or (
        bool(runtime) and resolved == Path(runtime or "").resolve()
    )


def baseline_path(root: Path, prefix: Path) -> Path:
    """Identify the qualification receipt for a repository and interpreter."""
    key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()
    return prefix / f".forge-environment-{key}.sha256"


def selected_python(root: Path) -> Path | None:
    """Select an existing project environment without creating or modifying it."""
    override = os.environ.get("FORGE_CI_PYTHON")
    if override:
        interpreter = Path(override).expanduser().absolute()
        if not interpreter.is_file():
            raise ValueError(
                "Selected quality interpreter is missing; run repository bootstrap "
                "(forge init --provision for shared consumers)"
            )
        if _host_prefix(interpreter.parent.parent):
            raise ValueError("The shared Forge runtime is not a project quality environment")
        if os.environ.get("FORGE_RUNTIME") or (interpreter.parent.parent / "pyvenv.cfg").exists():
            check_environment_path(interpreter)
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


def verify_interpreter(interpreter: Path, *, hosted: bool = False, tests: bool = False) -> None:
    """Verify isolated interpreter identity and required engine imports."""
    result = subprocess.run(
        [
            str(interpreter),
            "-I",
            "-c",
            (
                ("import forge_ci_engine.telemetry; " if tests else "")
                + "import json, sys, sysconfig; import forge_ci.cli, "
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
        raise ValueError(
            "Quality interpreter or engine imports failed; run repository bootstrap\n"
            + result.stderr.strip()
        )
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
            raise ValueError(
                "Quality Python ABI mismatch; rebuild with repository bootstrap\n"
                + base_result.stderr.strip()
            )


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


@contextmanager
def recover_environment(directory: Path, base_python: Path) -> Iterator[Path]:
    """Create or replace a broken project venv at its final path under a setup lock."""
    directory.parent.mkdir(parents=True, exist_ok=True)
    lock = directory.with_name(directory.name + ".setup.lock")
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError(f"Environment setup is active or {lock} needs review") from exc
    previous = lock / "previous"
    rebuilding = False
    completed = False
    interpreter = directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    try:
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise ValueError(f"Unsafe quality environment: {directory}")
        if directory.exists():
            try:
                check_environment_path(interpreter)
                verify_interpreter(interpreter)
            except (OSError, ValueError, subprocess.SubprocessError):
                directory.rename(previous)
                rebuilding = True
                print(f"Rebuilding quality environment: {directory}", flush=True)
        else:
            rebuilding = True
        if rebuilding:
            subprocess.run(
                [str(base_python), "-I", "-m", "venv", str(directory)],
                env=activated_environment(base_python),
                check=True,
            )
            check_environment_path(interpreter)
        yield interpreter
        completed = True
    except BaseException:
        if rebuilding:
            if directory.exists():
                shutil.rmtree(directory)
            if previous.exists():
                previous.rename(directory)
        raise
    finally:
        # If rollback itself fails, retain the previous environment and lock for recovery.
        if not previous.exists():
            lock.rmdir()
        elif completed:
            shutil.rmtree(lock)


def require_baseline(root: Path, interpreter: Path | None = None) -> None:
    """Reject missing or stale provisioning evidence before any quality stage."""
    interpreter = interpreter or Path(sys.executable)
    prefix = interpreter.parent.parent
    lock = prefix.with_name(prefix.name + ".setup.lock")
    if lock.exists() or lock.is_symlink():
        raise ValueError(f"Quality environment setup is active or {lock} needs review")
    status = subprocess.call(
        [str(interpreter), "-I", "-m", "forge_ci.environment_health", "--require-baseline"],
        cwd=root,
        env=activated_environment(interpreter),
    )
    if status:
        raise ValueError("Environment qualification failed; run setup-tools")


def qualify_environment(
    root: Path, action: str, arguments: list[str], *, hosted: bool
) -> int | None:
    """Select and qualify the project interpreter before delegating any quality work."""
    interpreter = selected_python(root)
    if interpreter is None and (in_host_runtime() or not hosted):
        raise ValueError("No repository quality environment; run the repository bootstrap first.")
    selected = interpreter or Path(sys.executable)
    switching = selected != Path(sys.executable)
    if action != "doctor" or switching:
        from forge_ci.language import repository_language

        options = arguments[: arguments.index("--")] if "--" in arguments else arguments
        delegate_repair = (
            switching
            and action == "fix"
            and "--autonomous" in options
            and "--dry-run" not in options
            and not hosted
        )
        setup = action in {"doctor", "setup", "setup-tools", "sync-tools"}
        tests = (
            not setup
            and (root / "forge-ci.toml").is_file()
            and repository_language(root) in {"python", "mixed"}
        )
        if tests and not delegate_repair:
            verify_interpreter(selected, hosted=hosted, tests=True)
        else:
            verify_interpreter(selected, hosted=hosted)
    if (
        action not in {"doctor", "setup", "setup-tools", "sync-tools"}
        and not hosted
        and not delegate_repair
    ):
        require_baseline(root, selected)
    if switching:
        print(f"Quality interpreter: {selected}", flush=True)
        # Preserve the stable CLI protocol for consumers pinned to an older engine.
        return subprocess.call(
            [str(selected), "-I", "-m", "forge_ci", *arguments],
            env=activated_environment(selected),
        )
    return None
