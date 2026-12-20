"""Python quality command adapter."""

import sys


def mypy_command(*, android: bool) -> list[str]:
    """Return a platform-compatible mypy command."""
    command = [sys.executable, "-m", "mypy", "--no-incremental"]
    if android:
        command.append("--no-native-parser")
    return command


def commands(action: str, *, android: bool) -> list[list[str]]:
    """Return argument vectors for a supported Python quality action."""
    typing = mypy_command(android=android)
    checks = [["ruff", "check", "."], ["ruff", "format", "--check", "."]]
    tests = [sys.executable, "-m", "pytest"]
    return {
        "check": checks,
        "format": [["ruff", "format", "."]],
        "fix": [
            ["ruff", "check", "--fix", "--no-unsafe-fixes", "."],
            ["ruff", "format", "."],
        ],
        "types": [typing],
        "test": [tests],
        "build": [[sys.executable, "-m", "build"]],
        "validate": [*checks, typing, tests],
    }[action]


def main() -> int:
    """Execute mypy with the platform-compatible parser."""
    import subprocess

    from forge_ci.environment import is_termux

    return subprocess.call([*mypy_command(android=is_termux()), *sys.argv[1:]])


if __name__ == "__main__":
    raise SystemExit(main())
