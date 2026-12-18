"""Install constrained project dependencies in the shared quality environment."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from forge_ci.native_packages import PACKAGES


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
