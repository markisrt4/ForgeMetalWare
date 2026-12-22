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
    from contextlib import ExitStack

    from forge_core.live_report import LiveReport, StageEvent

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
        renderer = LiveReport(provisioning=True)
    except KeyboardInterrupt:
        return 130
    message = ""
    log_path = None

    def run(stage: str, arguments: list[str]) -> None:
        if log is None:
            subprocess.run(arguments, env=environment, check=True)
            return

        from forge_ci.native_diagnostics import run_followed
        from forge_core.process_control import run_owned

        renderer.stage(StageEvent(stage, "RUN"))
        log.write(f"\n===== {stage} =====\n".encode())
        log.flush()
        try:
            run_followed(
                log.file,
                renderer,
                run_owned,
                arguments,
                env=environment,
                check=True,
                on_cancel=renderer.cancel,
            )
        except KeyboardInterrupt:
            renderer.stage(StageEvent(stage, "CANCELLED"))
            log.write(b"\nProvisioning cancelled by user.\n")
            raise
        except (OSError, subprocess.CalledProcessError):
            renderer.stage(StageEvent(stage, "FAIL"))
            raise
        renderer.stage(StageEvent(stage, "PASS"))

    try:
        with ExitStack() as stack:
            log = None
            if renderer.live is not None:
                log = stack.enter_context(
                    tempfile.NamedTemporaryFile(
                        prefix="forge-provision-", suffix=".log", delete=False
                    )
                )
                log_path = log.name
            directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="forge-provision-"))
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
                    run(
                        "Native packages",
                        [
                            sys.executable,
                            "-I",
                            "-m",
                            "forge_ci.native_packages",
                            str(constraints),
                            *args.native,
                        ],
                    )
            if constraints is not None:
                command.extend(["-c", str(constraints)])
            run("pip", [*command, *requirements])
            for module in ("forge_ci.dependencies", "forge_ci.verify_tools"):
                run(module, [sys.executable, "-I", "-m", module])
    except KeyboardInterrupt:
        message = "Provisioning cancelled by user."
        return 130
    except (OSError, subprocess.CalledProcessError) as exc:
        message = f"Provisioning failed: {exc}"
        if renderer.provision and log_path:
            task = renderer.provision
            if isinstance(exc, subprocess.CalledProcessError):
                message = f"Provisioning failed with exit code {exc.returncode}."
            lines = renderer.recent_lines()
            if task.failure and task.failure not in lines:
                lines.insert(0, task.failure)
            if task.stage_name:
                message = f"Stage: {task.stage_name}\n" + "\n".join([*lines, message])
        return 1
    finally:
        renderer.close()
        if message:
            print(message, file=sys.stderr)
        if log_path:
            print(f"Diagnostic log: {log_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
