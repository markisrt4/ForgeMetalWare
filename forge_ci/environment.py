"""Create and locate repository-specific quality environments."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from forge_core.quality_environment import (
    RelocatedEnvironment,
    check_environment_path,
    in_host_runtime,
    quality_python,
    selected_python,
)
from forge_core.toolchain import is_termux, platform_tool, ruff_executable

__all__ = [
    "RelocatedEnvironment",
    "activated_environment",
    "check_environment_path",
    "in_host_runtime",
    "is_termux",
    "platform_tool",
    "provision",
    "quality_python",
    "ruff_executable",
    "selected_python",
]


def provision(root: Path) -> Path:
    """Create an isolated environment without replacing an existing one."""
    interpreter = quality_python(root)
    directory = root / ".venv-quality"
    if directory.exists():
        check_environment_path(interpreter)
    else:
        subprocess.run([sys.executable, "-m", "venv", str(directory)], check=True)
    return interpreter


def baseline_path(root: Path, prefix: Path) -> Path:
    """Identify the qualification receipt for a repository and interpreter."""
    key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()
    return prefix / f".forge-environment-{key}.sha256"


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
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                if isinstance(exc, RelocatedEnvironment):
                    report_relocation(exc)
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
        raise ValueError("Environment qualification failed; run forge-ci setup or forge init --provision")


def report_relocation(error: RelocatedEnvironment) -> None:
    """Retain early failures even before the validation renderer is running."""
    import sqlite3
    import tempfile

    from forge_ci.clipboard import copy
    from forge_ci.clipboard_session import submit
    from forge_core.diagnostic_store import DiagnosticStore
    from forge_core.live_report import LiveReport

    message = str(error)
    print(message, file=sys.stderr, flush=True)
    report = LiveReport(provisioning=True)
    try:
        if report.live is not None:
            report.maintenance(message)
    finally:
        report.close()
    try:
        with tempfile.NamedTemporaryFile(
            prefix="forge-relocation-", suffix=".log", delete=False
        ) as log:
            log.write((message + "\n").encode())
        detail = f"Diagnostic log: {log.name}"
        print(detail, file=sys.stderr)
        payload = (message + "\n" + detail + "\n").encode()
        DiagnosticStore(error.directory.parent).append(payload)
        submit(payload, copy)
    except (OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"Diagnostic storage unavailable: {exc}", file=sys.stderr)


def qualify_environment(
    root: Path, action: str, arguments: list[str], *, hosted: bool
) -> int | None:
    """Select and qualify the project interpreter before delegating any quality work."""
    try:
        interpreter = selected_python(root)
    except RelocatedEnvironment as exc:
        if (
            not hosted
            and action in {"setup", "setup-tools"}
            and exc.directory == root / ".venv-quality"
            and (root / "forge_ci/bootstrap.py").is_file()
        ):
            from forge_ci.bootstrap import bootstrap

            bootstrap(root, arguments)
            return 0
        report_relocation(exc)
        raise
    if interpreter is None and (in_host_runtime() or not hosted):
        raise ValueError("No repository quality environment; run the repository bootstrap first.")
    selected = interpreter or Path(sys.executable)
    switching = selected != Path(sys.executable)
    if action != "doctor" or switching:
        from forge_ci.language import repository_language

        options = arguments[: arguments.index("--")] if "--" in arguments else arguments
        delegate_repair = (
            switching
            and action in {"fix", "validate"}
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
