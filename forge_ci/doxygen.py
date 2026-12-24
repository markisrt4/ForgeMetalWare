"""Generate documentation with an explicitly pinned Doxygen version."""

import subprocess
import sys
import tempfile
from pathlib import Path

from forge_ci.environment import platform_tool
from forge_ci.policy import documentation_status


def warnings(path: Path) -> list[str]:
    """Keep generator diagnostics visible when using Doxygen's warning log."""
    text = path.read_text(errors="replace") if path.exists() else ""
    if text:
        print(text, file=sys.stderr, end="")
    return [line for line in text.splitlines() if line.strip()]


def main() -> int:
    """Verify the installed generator before invoking it."""
    version, config, *options = sys.argv[1:]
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
        if not options:
            return subprocess.run([executable, config], check=False).returncode
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "warnings.log"
            settings = Path(config).read_text() + f'\nWARN_AS_ERROR = NO\nWARN_LOGFILE = "{log}"\n'
            status = subprocess.run(
                [executable, "-"], input=settings, text=True, check=False
            ).returncode
            findings = warnings(log)
            return 1 if status else documentation_status(findings, options[1:])
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Doxygen unavailable: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
