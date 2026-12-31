"""Transactional project provisioning against a selected Forge runtime."""

import json
import os
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from forge_core.ecosystem import Record, location
from forge_core.platform import project_environment
from forge_core.qualification import baseline_path
from forge_core.quality_environment import RelocatedEnvironment, check_environment_path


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
    environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    directory = interpreter.parent
    environment["PATH"] = os.pathsep.join((str(directory), environment.get("PATH", os.defpath)))
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)
    environment.pop("VIRTUAL_ENV", None)
    if (directory.parent / "pyvenv.cfg").is_file():
        environment["VIRTUAL_ENV"] = str(directory.parent)
    return environment


@contextmanager
def recover_environment(
    directory: Path,
    base_python: Path,
    *,
    verify: Callable[[Path], None] = verify_interpreter,
    relocation: Callable[[RelocatedEnvironment], None] | None = None,
) -> Iterator[Path]:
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
                verify(interpreter)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                if isinstance(exc, RelocatedEnvironment) and relocation is not None:
                    relocation(exc)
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


def provision(
    root: Path,
    runtime: Path,
    *,
    preflight: Callable[[Path, Record], None] | None = None,
    relocation: Callable[[RelocatedEnvironment], None] | None = None,
) -> None:
    """Require policy approval before touching the project environment."""
    target = project_environment(root, runtime)
    settings = tomllib.loads((root / "forge-ci.toml").read_text())
    if preflight is None:
        interpreter = runtime / "bin/python"
        subprocess.run(
            [str(interpreter), "-I", "-m", "forge_ci", "--repo", str(root), "policy-preflight"],
            cwd=root,
            env=activated_environment(interpreter),
            stdout=sys.stderr,
            check=True,
        )
    else:
        preflight(root, settings)
    language = settings.get("language", "python")
    with recover_environment(target, runtime / "bin/python", relocation=relocation) as python:
        site = next(target.glob("lib/python*/site-packages"))
        shared = next(runtime.glob("lib/python*/site-packages"))
        link = site / "forgemetalware.pth"
        if link.is_symlink():
            raise ValueError(f"Unsafe runtime link: {link}")
        link.write_text(str(shared) + "\n")
        env = activated_environment(python)
        env.update(
            FORGE_CI_PYTHON=str(python),
            FORGE_PROJECT_PYTHON=str(python),
            FORGE_CI_PIP_MODE="auto",
            PIP_CACHE_DIR=str(location("cache") / "pip"),
        )
        verify_interpreter(python)
        baseline = baseline_path(root, target)
        baseline.unlink(missing_ok=True)
        try:
            subprocess.run(
                [str(python), "-I", "-m", "forge_ci", "--repo", str(root), "consumer-setup"],
                cwd=root,
                env=env,
                stdout=sys.stderr,
                check=True,
            )
            if language in {"python", "mixed"}:
                verify_interpreter(python, tests=True)
            subprocess.run(
                [str(python), "-I", "-m", "forge_ci.environment_health", "--require-baseline"],
                cwd=root,
                env=env,
                stdout=sys.stderr,
                check=True,
            )
        except BaseException:
            baseline.unlink(missing_ok=True)
            raise
