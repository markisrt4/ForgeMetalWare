"""Verify and explicitly synchronize the pinned Python quality toolchain."""

import argparse
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import InvalidVersion, Version

from forge_ci.environment import is_termux, ruff_executable
from forge_ci.policy import TOOL_VERSIONS
from forge_ci.termux_compat import check_dependencies

PYTHON_TOOLS = ("ruff", "mypy", "pytest")
TERMUX_RUFF_MIN = Version(TOOL_VERSIONS["ruff"])
TERMUX_RUFF_MAX = Version("0.18.0")


def compatible_ruff(version: str) -> bool:
    """Accept stable Termux patch releases within the supported series."""
    try:
        actual = Version(version)
    except InvalidVersion:
        return False
    return TERMUX_RUFF_MIN <= actual < TERMUX_RUFF_MAX and not actual.is_prerelease


def check_tool(tool: str) -> str | None:
    """Return a diagnostic if the executable does not report the pinned version."""
    command = [ruff_executable()] if tool == "ruff" else [sys.executable, "-I", "-m", tool]
    executable = " ".join(command)
    try:
        result = subprocess.run([*command, "--version"], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = (
            (exc.stderr or exc.stdout or str(exc))
            if isinstance(exc, subprocess.CalledProcessError)
            else str(exc)
        )
        if tool == "ruff" and (candidate := shutil.which("ruff")):
            rejected = Path(candidate).absolute()
            if str(rejected) != executable:
                detail += f"\nRejected PATH candidate ({rejected})"
        return f"{tool}: unavailable or failed to report its version. Selected ({executable})\n{detail.strip()}"
    expected = TOOL_VERSIONS[tool]
    output = result.stdout.strip()
    parts = output.split()
    if tool == "ruff" and is_termux():
        if len(parts) >= 2 and parts[0] == tool and compatible_ruff(parts[1]):
            return None
        return (
            f"ruff: supported Termux range >={TERMUX_RUFF_MIN},<{TERMUX_RUFF_MAX}; "
            f"got {output} ({executable})"
        )
    if parts[:2] != [tool, expected]:
        return f"{tool}: expected {expected}, got {output} ({executable})"
    return None


def report_problem(tool: str, problem: str) -> None:
    """Point users to the explicit repair appropriate for the tool."""
    print(problem, file=sys.stderr)
    if tool == "ruff" and is_termux():
        print(
            "Inspect pkg policy ruff. If missing, use pkg install ruff; if installed but "
            "incompatible, select a supported package version or update Forge CI policy. "
            "Do not blindly upgrade or install pip Ruff.",
            file=sys.stderr,
        )
    else:
        print("Run forge-ci sync-tools in the quality environment.", file=sys.stderr)


def rich_problem() -> str | None:
    """Check the dashboard dependency in the active interpreter."""
    try:
        if Version(metadata.version("rich")) < Version("13"):
            return "Rich >=13 is required; run forge-ci sync-tools."
        __import__("rich.live")
    except (ImportError, metadata.PackageNotFoundError, ValueError):
        return "Rich unavailable; run forge-ci sync-tools."
    return None


def mypy_problem() -> str | None:
    """Verify that the managed parser can analyze Python source."""
    from forge_ci.python_adapter import mypy_command

    command = [
        *mypy_command(android=is_termux()),
        "--strict",
        "--cache-dir",
        "/dev/null",
        "--config-file",
        "",
        "-c",
        "def probe(value: int) -> int: return value",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"mypy functional preflight failed: {exc}"
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        return f"mypy functional preflight failed: {detail}"
    return None


def verify() -> int:
    """Check all pinned executable versions without changing the environment."""
    status = 0
    for tool in PYTHON_TOOLS:
        if problem := check_tool(tool):
            report_problem(tool, problem)
            status = 1
    if problem := rich_problem():
        print(problem, file=sys.stderr)
        status = 1
    if status == 0 and (problem := mypy_problem()):
        print(problem, file=sys.stderr)
        status = 1
    return status


def sync_tools(*, check_environment: bool = True) -> int:
    """Install only missing or mismatched pins, then check the environment."""
    if sys.prefix == sys.base_prefix:
        print(
            "forge-ci sync-tools requires a quality virtual environment.",
            file=sys.stderr,
        )
        return 1

    termux = is_termux()
    if termux and (problem := check_tool("ruff")):
        report_problem("ruff", problem)
        return 1

    changed = []
    damaged = []
    for tool in PYTHON_TOOLS:
        if termux and tool == "ruff":
            continue
        expected = TOOL_VERSIONS[tool]
        pin = f"{tool}=={expected}"
        try:
            installed = metadata.version(tool)
        except metadata.PackageNotFoundError:
            installed = None
        if installed != expected:
            changed.append(pin)
        elif check_tool(tool):
            damaged.append(pin)

    if rich_problem():
        try:
            installed_rich = Version(metadata.version("rich"))
        except (metadata.PackageNotFoundError, ValueError):
            changed.append("rich>=13")
        else:
            if installed_rich < Version("13"):
                changed.append("rich>=13")
            else:
                damaged.append("rich>=13")

    pip = [sys.executable, "-I", "-m", "pip"]
    try:
        if changed:
            install = (
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "forge_ci.provision",
                    "--install-only",
                    "--",
                ]
                if termux
                else [*pip, "install"]
            )
            subprocess.run([*install, *changed], check=True)
        if damaged:
            subprocess.run(
                [*pip, "install", "--force-reinstall", "--no-deps", *damaged],
                check=True,
            )
        if verify():
            return 1
        if check_environment:
            check_dependencies(pip)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Tool synchronization failed: {exc}", file=sys.stderr)
        return 1
    print("Quality tools satisfy the platform version policy.")
    return 0


def missing_requirements(pins: list[str]) -> list[str]:
    """Check setup requirements in the interpreter that will run the tools."""
    missing = []
    for pin in pins:
        requirement = Requirement(pin)
        try:
            installed = metadata.version(requirement.name)
        except metadata.PackageNotFoundError:
            installed = None
        if installed is None or installed not in requirement.specifier:
            missing.append(pin)
    return missing


def main() -> int:
    """Reject missing or mismatched quality tools."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-build", action="store_true")
    parser.add_argument("--require", action="append", default=[])
    parser.add_argument("--sync-for-setup", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.sync_for_setup:
        return sync_tools(check_environment=False)
    status = verify()
    for pin in missing_requirements(args.require):
        print(f"Missing or incompatible setup dependency: {pin}", file=sys.stderr)
        status = 1
    if args.require_build:
        try:
            subprocess.run(
                [sys.executable, "-I", "-m", "build", "--version"],
                capture_output=True,
                check=True,
            )
        except (OSError, subprocess.CalledProcessError):
            print(
                "build: required for library packaging; run forge-ci setup-tools",
                file=sys.stderr,
            )
            status = 1
    return status


if __name__ == "__main__":
    raise SystemExit(main())
