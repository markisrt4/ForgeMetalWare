"""Generate documentation with an explicitly pinned Doxygen version."""

import subprocess
import sys

from forge_ci.environment import platform_tool


def main() -> int:
    """Verify the installed generator before invoking it."""
    version, config = sys.argv[1:]
    executable = platform_tool("doxygen")
    if executable is None:
        print("Doxygen unavailable")
        return 1
    try:
        result = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, check=True
        )
        installed = result.stdout.strip().split()
        if not installed or installed[0] != version:
            print(f"Doxygen {version} required; found {result.stdout.strip()} ({executable})")
            return 1
        return subprocess.run([executable, config], check=False).returncode
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Doxygen unavailable: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
