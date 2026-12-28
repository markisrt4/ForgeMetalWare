"""Bootstrap this source checkout with the host Python standard library."""

import argparse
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
        env = activated_environment(python)
        env.update(FORGE_CI_PYTHON=str(python), FORGE_PROJECT_PYTHON=str(python))
        env["FORGE_CI_PIP_MODE"] = "update" if update or arguments else "auto"
        baseline = baseline_path(root, directory)
        baseline.unlink(missing_ok=True)

        def run(*args: str) -> None:
            subprocess.run([str(python), "-I", "-m", *args], env=env, cwd=root, check=True)

        pip = ("pip", "--isolated", "--disable-pip-version-check", "install")
        if requires:
            run(*pip, *requires)
        run(*pip, "--no-build-isolation", "--editable", ".")
        # A delegated --repo may be relative to the original caller.
        subprocess.run(
            [str(python), "-I", "-m", "forge_ci", *(arguments or ["setup-tools"])],
            cwd=Path.cwd() if arguments else root,
            env=env,
            check=True,
        )
        verify_interpreter(python, tests=True)
        if not arguments or "setup-tools" in arguments:
            run("forge_ci.environment_health", "--record", "--project")
        run("forge_ci.environment_health", "--require-baseline")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update", action="store_true", help="Refresh isolated pip even on repeat provisioning"
    )
    options = parser.parse_args()
    try:
        bootstrap(Path.cwd().resolve(), update=options.update)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Source bootstrap failed: {error}")
