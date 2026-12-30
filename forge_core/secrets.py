"""Run Gitleaks without forwarding secret-bearing diagnostics."""

import subprocess
from pathlib import Path


def scan_secrets(root: Path, *, history: bool, config: Path) -> int:
    """Return 0 for clean, 1 for secrets, or 2 for incomplete scanning."""
    mode = "git" if history else "dir"
    try:
        result = subprocess.run(
            [
                "gitleaks",
                mode,
                *(["--log-opts=--all HEAD"] if history else []),
                "--redact=100",
                "--no-banner",
                "--exit-code=10",
                "--config",
                str(config.resolve()),
                str(root.resolve()),
            ],
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 2
    if result.returncode == 10:
        return 1
    return 0 if result.returncode == 0 else 2
