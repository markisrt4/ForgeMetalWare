"""Install constrained project dependencies in the shared quality environment."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from importlib.resources import files
from pathlib import Path

from forge_ci.environment import is_termux
from forge_ci.native_packages import PACKAGES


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


def configured_setup(root: Path, settings: dict[str, object], *, doxygen: bool) -> None:
    """Run the existing provisioner in the selected project interpreter."""
    python = os.environ.get("FORGE_PROJECT_PYTHON", str(root / ".venv-quality/bin/python"))
    arguments = configured_arguments(settings, termux=is_termux())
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


def main() -> int:
    """Install project dependencies while preserving native Termux packages."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--constraints", type=Path)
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
    android = sys.platform == "android"
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PATH"] = (
        str(Path(sys.executable).parent) + os.pathsep + environment.get("PATH", "")
    )
    try:
        with tempfile.TemporaryDirectory(prefix="forge-provision-") as directory:
            command = [sys.executable, "-m", "pip", "--isolated", "install"]
            constraints = args.constraints
            if android and (args.native or args.drop_constraint):
                constraints = Path(directory) / "constraints.txt"
                excluded = {name.lower() for name in args.native + args.drop_constraint}
                lines = (
                    args.constraints.read_text(encoding="utf-8").splitlines()
                    if args.constraints
                    else []
                )
                constraints.write_text(
                    "".join(
                        line + "\n"
                        for line in lines
                        if line.split("==", 1)[0].strip().lower() not in excluded
                    ),
                    encoding="utf-8",
                )
                if args.native:
                    subprocess.run(
                        [
                            sys.executable,
                            "-I",
                            "-m",
                            "forge_ci.native_packages",
                            str(constraints),
                            *args.native,
                        ],
                        env=environment,
                        check=True,
                    )
            if constraints is not None:
                command.extend(["-c", str(constraints)])
            subprocess.run([*command, *requirements], env=environment, check=True)
            for module in ("forge_ci.dependencies", "forge_ci.verify_tools"):
                subprocess.run([sys.executable, "-I", "-m", module], env=environment, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Provisioning failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
