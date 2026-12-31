"""Bootstrap this source checkout with the host Python standard library."""

import argparse
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from forge_ci.environment import (
    activated_environment,
    baseline_path,
    quality_python,
    recover_environment,
    verify_interpreter,
)


def local_environment(python: Path) -> dict[str, str]:
    """Prefer the local engine and remove inherited host-runtime selectors."""
    env = activated_environment(python)
    for key in ("FORGE_RUNTIME", "FORGE_PLATFORM_DIGEST", "PYTHONHOME", "PYTHONPATH"):
        env.pop(key, None)
    env.update(FORGE_CI_PYTHON=str(python), FORGE_PROJECT_PYTHON=str(python))
    return env


def verify_local(root: Path, python: Path, env: dict[str, str]) -> None:
    """Run the checkout-owned verifier without importing from the working directory."""
    subprocess.run(
        [str(python), "-I", str(root / "forge_ci/source_identity.py")],
        env=env,
        cwd=root,
        check=True,
    )


def local_command(root: Path, arguments: list[str]) -> int:
    """Run a verified checkout module, ignoring similarly named global scripts."""
    modules = {"forge-ci": "forge_ci", "forge-release": "forge_ci.release"}
    if not arguments or arguments[0] not in modules:
        raise ValueError("Select --run forge-ci or --run forge-release")
    python = quality_python(root)
    env = local_environment(python)
    try:
        verify_local(root, python, env)
    except subprocess.CalledProcessError:
        if arguments[:2] != ["forge-release", "release"]:
            raise
        # A prepared release may have advanced the checkout version before
        # the previous session could refresh its dedicated environment.
        bootstrap(root)
        python = quality_python(root)
        env = local_environment(python)
        verify_local(root, python, env)
    command = [str(python), "-I", "-m", modules[arguments[0]], *arguments[1:]]
    if os.name == "posix":
        # Keep a single foreground terminal owner through cancellation and rollback.
        os.chdir(root)
        os.execve(str(python), command, env)
    return subprocess.call(command, env=env, cwd=root)


def bootstrap(root: Path, arguments: list[str] | None = None, *, update: bool = False) -> None:
    """Qualify an editable source install before retiring the old environment."""
    with (root / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)
    if project.get("project", {}).get("name") != "forge-ci":
        raise ValueError("Run from the forge-devcore source root")
    requires = project.get("build-system", {}).get("requires")
    if not isinstance(requires, list) or not all(
        isinstance(r, str) and r and not r.startswith("-") for r in requires
    ):
        raise ValueError("Invalid build-system.requires")
    directory = quality_python(root).parent.parent
    if directory.exists() and not (directory / "pyvenv.cfg").is_file():
        raise ValueError(f"Refusing to replace an unrecognized directory {directory}")
    base = Path(getattr(sys, "_base_executable", sys.executable))
    with recover_environment(directory, base) as python:
        env = local_environment(python)
        env["FORGE_CI_PIP_MODE"] = "update" if update or arguments else "auto"
        baseline = baseline_path(root, directory)
        baseline.unlink(missing_ok=True)

        def run(*args: str) -> None:
            subprocess.run([str(python), "-I", "-m", *args], env=env, cwd=root, check=True)

        pip = ("pip", "--isolated", "--disable-pip-version-check", "install")
        if requires:
            run(*pip, *requires)
        run(*pip, "--no-build-isolation", "--editable", ".")
        verify_local(root, python, env)
        # A delegated --repo may be relative to the original caller.
        subprocess.run(
            [str(python), "-I", "-m", "forge_ci", *(arguments or ["setup"])],
            cwd=Path.cwd() if arguments else root,
            env=env,
            check=True,
        )
        verify_interpreter(python, tests=True)
        verify_local(root, python, env)
        if arguments and "setup-tools" in arguments:
            run("forge_ci.environment_health", "--record", "--project")
        run("forge_ci.environment_health", "--require-baseline")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update", action="store_true", help="Refresh isolated pip even on repeat provisioning"
    )
    parser.add_argument(
        "--run",
        nargs=argparse.REMAINDER,
        help="Run local forge-ci or forge-release without provisioning",
    )
    options = parser.parse_args()
    try:
        root = Path.cwd().resolve()
        if Path(__file__).resolve() != root / "forge_ci/bootstrap.py":
            raise ValueError("Run from the DevCore checkout root")
        if options.run is not None:
            sys.exit(local_command(root, options.run))
        bootstrap(root, update=options.update)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Source bootstrap failed: {error}")
