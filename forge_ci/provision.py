"""Install constrained project dependencies in the shared quality environment."""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
from importlib import metadata
from importlib.resources import files
from pathlib import Path
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from forge_ci.environment import is_termux
from forge_ci.native_packages import PACKAGES
from forge_ci.revision_declarations import Dependency


def retained_constraints(lines: list[str], drop: list[str]) -> list[str]:
    """Preserve consumer constraints unless their removal was explicitly requested."""
    if not drop:
        return lines
    excluded = {canonicalize_name(name) for name in drop}
    retained: list[str] = []
    for line in lines:
        requirement = re.split(r"\s+#", line, maxsplit=1)[0].strip()
        try:
            name = canonicalize_name(Requirement(requirement).name)
        except InvalidRequirement:
            retained.append(line)
            continue
        if name not in excluded:
            retained.append(line)
    return retained


def tool_requirements(testing: dict[str, Any], *, build: bool) -> list[str]:
    """Use the same testing and packaging requirements for both setup modes."""
    from forge_ci_engine.incremental import VERSION

    pins = []
    if testing.get("parallel") is True:
        pins.append("pytest-xdist>=3.6,<4")
    if testing.get("incremental") is True:
        pins.append(f"pytest-testmon=={VERSION}")
    if build:
        pins.append("build>=1.2")
    return pins


def native_requirements(dependencies: dict[str, Dependency]) -> list[str]:
    """Select supported Termux packages from the actual dependency graph."""
    return sorted(
        name
        for name, dep in dependencies.items()
        if name in PACKAGES and not dep.optional and not dep.source
    )


def configured_arguments(settings: object, *, termux: bool) -> list[str]:
    """Validate declarative provisioning arguments without executing project code."""
    if not isinstance(settings, dict) or settings.keys() - {
        "constraints",
        "native",
        "requirements",
        "termux_requirements",
        "checkout_import",
    }:
        raise ValueError("Invalid consumer provisioning settings")
    constraints = settings.get("constraints")
    native = settings.get("native", [])
    module = settings.get("checkout_import")
    if constraints is not None and (
        not isinstance(constraints, str)
        or not constraints
        or Path(constraints).is_absolute()
        or ".." in Path(constraints).parts
    ):
        raise ValueError("Invalid provisioning constraints path")
    if not isinstance(native, list) or any(
        not isinstance(name, str) or name not in PACKAGES for name in native
    ):
        raise ValueError("Invalid native provisioning packages")
    if module is not None and (
        not isinstance(module, str) or not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", module)
    ):
        raise ValueError("Invalid checkout import")
    requirements = settings.get("requirements")
    alternate = settings.get("termux_requirements", requirements)
    validated: list[list[str]] = []
    for values in (requirements, alternate):
        if (
            not isinstance(values, list)
            or not values
            or any(not isinstance(value, str) or not value for value in values)
        ):
            raise ValueError("Invalid provisioning requirements")
        validated.append([str(value) for value in values])
    arguments = ["--constraints", constraints] if constraints else []
    for name in native:
        arguments.extend(["--native", name])
    return [*arguments, "--", *validated[int(termux)]]


def configured_setup(
    root: Path,
    settings: dict[str, object],
    *,
    doxygen: bool,
    extras: tuple[str, ...] | None = None,
) -> None:
    """Run the existing provisioner in the selected project interpreter."""
    python = os.environ.get("FORGE_PROJECT_PYTHON", str(root / ".venv-quality/bin/python"))
    termux = is_termux()
    if termux:
        from forge_ci.revisions import declarations, selected_extras

        selection = selected_extras(root) if extras is None else extras
        inferred = native_requirements(declarations(root, selection))
        native = settings.get("native", [])
        if isinstance(native, list):
            settings = {**settings, "native": list(dict.fromkeys([*native, *inferred]))}
    arguments = configured_arguments(settings, termux=termux)
    subprocess.run([python, "-I", "-m", "forge_ci.provision", *arguments], cwd=root, check=True)
    if module := settings.get("checkout_import"):
        subprocess.run(
            [
                python,
                "-I",
                "-c",
                (
                    "import importlib, pathlib, sys; "
                    "p = pathlib.Path(importlib.import_module(sys.argv[1]).__file__).resolve(); "
                    "print(p); "
                    "sys.exit(0 if p.is_relative_to(pathlib.Path('src').resolve()) else 1)"
                ),
                str(module),
            ],
            cwd=root,
            check=True,
        )
    if (
        doxygen
        and os.environ.get("QUALITY_SKIP_DOXYGEN") != "1"
        and sys.platform == "linux"
        and os.uname().machine == "x86_64"
        and not is_termux()
    ):
        subprocess.run(
            ["bash", str(files("forge_ci_engine").joinpath("install_quality_doxygen.sh")), "."],
            cwd=root,
            env={
                **os.environ,
                "PATH": str(Path(python).parent) + os.pathsep + os.environ.get("PATH", ""),
            },
            check=True,
        )


def checkout_version_repair(root: Path) -> list[str]:
    """Refresh only stale Forge CI checkout metadata in a dedicated environment."""
    manifest = root / "pyproject.toml"
    if not manifest.is_file():
        return []
    project = tomllib.loads(manifest.read_text(encoding="utf-8")).get("project", {})
    if project.get("name") != "forge-ci":
        return []
    expected = project.get("version")
    if not isinstance(expected, str) or not expected:
        raise ValueError("Forge CI checkout has no declared version")
    try:
        installed = metadata.version("forge-ci")
    except metadata.PackageNotFoundError:
        installed = None
    if installed == expected:
        from forge_ci.environment_health import checkout_source_drift

        if not checkout_source_drift(root):
            return []
    if sys.prefix == sys.base_prefix:
        raise ValueError("Checkout repair requires a dedicated quality environment")
    return [sys.executable, "-m", "pip", "install", "--no-deps", "-e", "."]


def main() -> int:
    """Install project dependencies while preserving native Termux packages."""
    from contextlib import ExitStack

    from forge_core.live_report import LiveReport, StageEvent

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--constraints", type=Path)
    parser.add_argument(
        "--install-only",
        action="store_true",
        help="Install dependencies without final quality verification",
    )
    parser.add_argument("--native", action="append", choices=sorted(PACKAGES), default=[])
    parser.add_argument("--drop-constraint", action="append", default=[])
    parser.add_argument("requirements", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    requirements = args.requirements
    if requirements and requirements[0] == "--":
        requirements = requirements[1:]
    if not requirements:
        parser.error("Provide project installation arguments after --")
    if sys.prefix == sys.base_prefix:
        parser.error("Activate the quality environment first")
    android = is_termux()
    if android:
        forbidden = {
            "--force-reinstall",
            "--ignore-installed",
            "--no-binary",
            "--only-binary",
            "--target",
            "--prefix",
            "--root",
            "--user",
            "-I",
            "-t",
        }
        for argument in requirements:
            if argument.split("=", 1)[0] in forbidden:
                parser.error(f"{argument}: incompatible with protected Termux native provisioning")
    environment = os.environ.copy()
    environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PATH"] = (
        str(Path(sys.executable).parent) + os.pathsep + environment.get("PATH", "")
    )
    try:
        renderer = LiveReport(provisioning=True)
    except KeyboardInterrupt:
        return 130
    message = ""
    log_path = None

    def run(stage: str, arguments: list[str]) -> None:
        if log is None:
            subprocess.run(arguments, env=environment, check=True)
            return

        from forge_ci.native_diagnostics import run_followed
        from forge_core.process_control import run_owned

        renderer.stage(StageEvent(stage, "RUN"))
        log.write(f"\n===== {stage} =====\n".encode())
        log.flush()
        try:
            run_followed(
                log.file,
                renderer,
                run_owned,
                arguments,
                env=environment,
                check=True,
                on_cancel=renderer.cancel,
            )
        except KeyboardInterrupt:
            renderer.stage(StageEvent(stage, "CANCELLED"))
            log.write(b"\nProvisioning cancelled by user.\n")
            raise
        except (OSError, subprocess.CalledProcessError):
            renderer.stage(StageEvent(stage, "FAIL"))
            raise
        renderer.stage(StageEvent(stage, "PASS"))

    try:
        with ExitStack() as stack:
            log = None
            if renderer.live is not None:
                log = stack.enter_context(
                    tempfile.NamedTemporaryFile(
                        prefix="forge-provision-", suffix=".log", delete=False
                    )
                )
                log_path = log.name
            directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="forge-provision-"))
            command = [
                sys.executable,
                "-m",
                "pip",
                "--isolated",
                "--disable-pip-version-check",
                "install",
            ]
            constraints = args.constraints
            if android:
                constraints = Path(directory) / "constraints.txt"
                lines = (
                    args.constraints.read_text(encoding="utf-8").splitlines()
                    if args.constraints
                    else []
                )
                constraints.write_text(
                    "".join(
                        line + "\n" for line in retained_constraints(lines, args.drop_constraint)
                    ),
                    encoding="utf-8",
                )
                if args.native:
                    run(
                        "Native packages",
                        [
                            sys.executable,
                            "-I",
                            "-m",
                            "forge_ci.native_packages",
                            str(constraints),
                            *args.native,
                        ],
                    )
            if android:
                assert constraints is not None
                run(
                    "Native Ruff",
                    [
                        sys.executable,
                        "-I",
                        "-m",
                        "forge_ci.termux_ruff",
                        str(constraints),
                    ],
                )
                command.append("--only-binary=ruff")
            if constraints is not None:
                command.extend(["-c", str(constraints)])
            if android and (inherited := os.environ.get("PIP_CONSTRAINT")):
                try:
                    inherited_paths = shlex.split(inherited)
                except ValueError as exc:
                    parser.error(f"Invalid PIP_CONSTRAINT: {exc}")
                for path in inherited_paths:
                    command.extend(["-c", path])
            run("pip", [*command, *requirements])
            if repair := checkout_version_repair(Path.cwd()):
                run("Checkout version repair", repair)
            if android:
                run(
                    "Native Ruff verification",
                    [
                        sys.executable,
                        "-I",
                        "-m",
                        "forge_ci.termux_ruff",
                        "--verify-only",
                    ],
                )
            if not args.install_only:
                for module in ("forge_ci.dependencies", "forge_ci.verify_tools"):
                    run(module, [sys.executable, "-I", "-m", module])
    except KeyboardInterrupt:
        message = "Provisioning cancelled by user."
        return 130
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        message = f"Provisioning failed: {exc}"
        if renderer.provision and log_path:
            task = renderer.provision
            if isinstance(exc, subprocess.CalledProcessError):
                message = f"Provisioning failed with exit code {exc.returncode}."
            lines = renderer.recent_lines()
            if task.failure and task.failure not in lines:
                lines.insert(0, task.failure)
            if task.stage_name:
                message = f"Stage: {task.stage_name}\n" + "\n".join([*lines, message])
        return 1
    finally:
        renderer.close()
        if message:
            print(message, file=sys.stderr)
        if log_path:
            print(f"Diagnostic log: {log_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
