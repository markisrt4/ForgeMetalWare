"""Offline OCI command construction and verified cleanup."""

import os
import signal
import subprocess


def isolated_command(runtime: str, name: str) -> list[str]:
    """Shared resource and isolation boundary for offline qualification."""
    if runtime not in ("docker", "podman"):
        raise ValueError("Unsupported OCI runtime")
    identity = (
        ["--userns=keep-id"] if runtime == "podman" else ["--user", f"{os.getuid()}:{os.getgid()}"]
    )
    return [
        runtime,
        "run",
        "--rm",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--cpus=2",
        "--memory=4g",
        "--pids-limit=512",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=512m",
        *identity,
    ]


def execute_container(
    command: list[str], runtime: str, name: str, *, timeout: int = 1500, quiet: bool = False
) -> int:
    """Execute a container and verify its removal on every exit path."""
    previous = signal.getsignal(signal.SIGTERM)

    def interrupt(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    try:
        if quiet:
            return subprocess.run(
                command,
                check=False,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
        return subprocess.run(command, check=False, timeout=timeout).returncode
    finally:
        signal.signal(signal.SIGTERM, previous)
        subprocess.run([runtime, "rm", "-f", name], check=False, timeout=30)
        remaining = subprocess.run(
            [runtime, "ps", "-a", "--filter", f"name={name}", "--format", "{{.Names}}"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if name in remaining.stdout.splitlines():
            raise RuntimeError("Native container cleanup failed")
