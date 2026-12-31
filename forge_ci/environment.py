"""Create and locate repository-specific quality environments."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from forge_core.project_provision import activated_environment, verify_interpreter
from forge_core.project_provision import recover_environment as recover_project
from forge_core.qualification import baseline_path as baseline_path  # noqa: PLC0414
from forge_core.quality_environment import (
    RelocatedEnvironment,
    check_environment_path,
    in_host_runtime,
    quality_python,
    selected_python,
    setup_action,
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
    "verify_interpreter",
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


@contextmanager
def recover_environment(directory: Path, base_python: Path) -> Iterator[Path]:
    """Retain CLI relocation diagnostics during transactional recovery."""
    with recover_project(
        directory, base_python, verify=verify_interpreter, relocation=report_relocation
    ) as python:
        yield python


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
        raise ValueError(
            f"Environment qualification failed. Run forge-ci {setup_action(root)} or forge init --provision"
        )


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
            and bool({"--autonomous", "--transactional"} & set(options))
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
