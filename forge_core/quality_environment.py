"""Resolve repository language and quality interpreters without running project code."""

import os
import shlex
import sys
import tomllib
from pathlib import Path


def quality_python(root: Path) -> Path:
    """Return the interpreter path without resolving its virtualenv symlink."""
    directory = root / ".venv-quality"
    if directory.is_symlink():
        raise ValueError("Quality environment must not be a symlink")
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


class RelocatedEnvironment(ValueError):
    """A recorded absolute path belongs to another checkout."""

    def __init__(self, file: Path, stale: str, expected: Path, directory: Path) -> None:
        self.directory = directory
        root = directory.parent
        recovery = (
            "python -m forge_ci.bootstrap"
            if (root / "forge_ci/bootstrap.py").is_file()
            else "forge init --provision"
        )
        kind = (
            "activation"
            if file.name == "activate"
            else "configuration"
            if file.name == "pyvenv.cfg"
            else "launcher"
        )
        super().__init__(
            f"Quality environment relocated. Stale {kind} {file}\nRecorded path: {stale}\nExpected path: {expected}\nRecovery from {root}: {recovery}"
        )


def check_environment_path(interpreter: Path) -> None:
    """Reject incomplete or relocated virtual environments before execution."""
    directory = interpreter.parent.parent
    if directory.is_symlink():
        raise ValueError("Quality environment must not be a symlink")
    config = directory / "pyvenv.cfg"
    if not config.is_file() or not interpreter.is_file():
        raise ValueError(
            f"Existing quality environment is incomplete. Run forge-ci {setup_action(directory.parent)} "
            "or forge init --provision"
        )
    for line in config.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if (
            key.strip() == "command"
            and " -m venv " in value
            and not value.rstrip().endswith(" " + str(directory.resolve()))
        ):
            recorded = value.partition(" -m venv ")[2].strip()
            start = recorded.find("/")
            raise RelocatedEnvironment(
                config, recorded[start:] if start >= 0 else recorded, directory.resolve(), directory
            )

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
                    raise RelocatedEnvironment(
                        activation, values[0], directory.resolve(), directory
                    )
    for name in (
        "forge-ci",
        "forge",
        "forge-clipboard",
        "forge-release",
        "forge-audit",
        "pip",
        "pip3",
        "pytest",
        "mypy",
    ):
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
            raise RelocatedEnvironment(
                launcher, str(target), interpreter.parent / target.name, directory
            )


def in_host_runtime() -> bool:
    """Identify the dedicated host runtime, not a project environment."""
    return _host_prefix(Path(sys.prefix))


def _host_prefix(prefix: Path) -> bool:
    resolved = prefix.resolve()
    runtime = os.environ.get("FORGE_RUNTIME")
    return resolved == (Path.home() / ".local/share/forge-ci/runtime").resolve() or (
        bool(runtime) and resolved == Path(runtime or "").resolve()
    )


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


def repository_language(root: Path) -> str:
    """Return the configured language, rejecting unsupported schemas."""
    with (root / "forge-ci.toml").open("rb") as stream:
        config = tomllib.load(stream)
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise ValueError("Unsupported repository configuration schema")
    language = config.get("language")
    if not isinstance(language, str) or language not in {"python", "c", "cpp", "mixed"}:
        raise ValueError("Unsupported repository language")
    return language


def setup_action(root: Path) -> str:
    """Select the supported remediation command, even before a baseline exists."""
    if (root / "forge-ci.toml").is_file():
        try:
            if repository_language(root) in {"c", "cpp"}:
                return "setup-tools"
        except (OSError, ValueError):
            return "init"
    return "setup"
