"""Run private current and history audits with no diagnostic clipboard or stdout payload."""

import argparse
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    """Require isolated local output and complete trusted inputs for both scans."""
    parser = argparse.ArgumentParser()
    for option in ("checkouts", "profiles", "output", "gitleaks"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    checkouts = args.checkouts.resolve(strict=True)
    output = args.output.resolve(strict=True)
    profiles = args.profiles.resolve(strict=True)
    config = args.gitleaks.resolve(strict=True)
    for directory in (output, profiles):
        info = directory.stat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            parser.error("Expected owner-only directories")
    if (
        any(
            path.is_relative_to(base)
            for path in (output, profiles, config)
            for base in (checkouts, root)
        )
        or not config.is_file()
    ):
        parser.error("Private inputs and output must be outside checkouts")
    destination = Path(tempfile.mkdtemp(prefix="certification-", dir=output))
    command = [
        sys.executable,
        "-I",
        "-m",
        "forge_audit.cli",
        "scan",
        "--all-repositories",
        str(root / "audit-repositories.toml"),
        "--checkout-root",
        str(checkouts),
        "--profile-dir",
        str(profiles),
        "--gitleaks-config",
        str(config),
        "--format",
        "json",
    ]
    result = 0
    for scope, flags in (
        ("current", ["--full"]),
        ("history", ["--history", "--commit-metadata"]),
    ):
        with (destination / (scope + ".json")).open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            code = subprocess.run(
                [*command, *flags],
                stdout=stream,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode
            stream.flush()
            os.fsync(stream.fileno())
        result = max(result, code if code in (0, 1) else 2)
    print(
        "Private audit finished. Review both reports in the protected output directory."
    )
    return result


if __name__ == "__main__":
    raise SystemExit(main())
