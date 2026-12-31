"""Execute native validation in an approved OCI image."""

from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path
from typing import Any

from forge_ci.native_build import build_directory
from forge_ci.registry import repository_entry


def execution_policy(registry: Path, repository: str) -> tuple[str, str]:
    """Read execution policy exclusively from the trusted engine registry."""
    entry = repository_entry(registry, repository)
    policy = entry.get("native_execution", {"runtime": "host"})
    if not isinstance(policy, dict):
        raise TypeError("Invalid native execution policy")
    runtime = policy.get("runtime")
    if runtime == "host" and policy.keys() == {"runtime"}:
        return "host", ""
    image = policy.get("image")
    if (
        runtime not in ("docker", "podman")
        or policy.keys() != {"runtime", "image"}
        or not isinstance(image, str)
        or not re.fullmatch(r"ghcr\.io/[a-z0-9][a-z0-9._/-]*@sha256:[a-f0-9]{64}", image)
        or ".." in image
        or "//" in image
    ):
        raise ValueError("Native execution requires an approved GHCR digest")
    return runtime, image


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


def container_command(
    runtime: str,
    image: str,
    root: Path,
    engine: Path,
    output: Path,
    target: Path,
    name: str,
) -> list[str]:
    """Construct a bounded, credential-free native validation command."""
    if runtime not in ("docker", "podman"):
        raise ValueError("Unsupported OCI runtime")
    for path in (root, engine, output, target):
        if not path.is_absolute() or any(char in str(path) for char in ",\n"):
            raise ValueError("Unsafe mount path")
    destination = Path("/workspace") / target.relative_to(root)
    return [
        *isolated_command(runtime, name),
        "--mount",
        f"type=bind,src={root},dst=/workspace,readonly",
        "--mount",
        f"type=bind,src={engine},dst=/engine,readonly",
        "--mount",
        f"type=bind,src={output},dst={destination}",
        "--env",
        "HOME=/tmp",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--env",
        "PYTHONPATH=/engine",
        "--workdir",
        "/",
        image,
        "python3",
        "-P",
        "-m",
        "forge_ci.native_container",
        "native",
        "--repo",
        "/workspace",
    ]


def application_setup(registry: Path, repository: str, root: Path) -> Path:
    """Resolve an explicitly approved application provisioning script."""
    entry = repository_entry(registry, repository)
    name = entry.get("python_setup")
    if not isinstance(name, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+)*\.sh", name
    ):
        raise ValueError("Application requires a trusted Python setup script")
    script = root / name
    if script.resolve() != script or not script.is_relative_to(root) or not script.is_file():
        raise ValueError("Invalid application provisioning script")
    return script


def validate_part(root: Path, part: str) -> int:
    """Run one language gate without recursively invoking mixed validation."""
    from forge_ci.cli import main

    with (root / "forge-ci.toml").open("rb") as stream:
        config = tomllib.load(stream)
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise ValueError("Invalid configuration schema")
    language = config.get("language")
    selected: dict[str, Any]
    if part == "python" and language == "mixed":
        selected = {key: value for key, value in config.items() if key != "native"}
        selected["language"] = "python"
    elif part == "native" and language in ("c", "cpp", "mixed"):
        selected = (
            {"schema_version": 1, "language": "cpp", "native": config.get("native")}
            if language == "mixed"
            else config
        )
    else:
        raise ValueError("Unexpected language for validation part")
    previous = sys.argv
    try:
        sys.argv = ["forge-ci", "--repo", str(root), "validate"]
        if part == "native":
            sys.argv.extend(["--profile", "full"])
        return main(_config=selected)
    finally:
        sys.argv = previous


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
                command, check=False, timeout=timeout, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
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


def run_container(root: Path, engine: Path, output: Path, runtime: str, image: str) -> int:
    """Pull the approved image and clean up the bounded validation container."""
    with (root / "forge-ci.toml").open("rb") as stream:
        config = tomllib.load(stream)
    target = build_directory(root, config["native"].get("build", {}))
    if output.resolve() != output or output.is_relative_to(root):
        raise ValueError("Output must be outside the source checkout")
    output.mkdir(parents=True, exist_ok=False)
    target.mkdir(parents=True, exist_ok=True)
    name = f"forge-native-{uuid.uuid4().hex}"
    command = container_command(runtime, image, root, engine, output, target, name)
    subprocess.run([runtime, "pull", image], check=True, timeout=300)
    return execute_container(command, runtime, name)


def main() -> int:
    """Run a trusted hosted validation entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("part", choices=("python", "native", "hosted"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--repository")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    root = args.repo.resolve()
    if args.part == "python" and args.engine is not None and args.repository is not None:
        with (root / "forge-ci.toml").open("rb") as stream:
            config = tomllib.load(stream)
        if config.get("profile") == "application":
            script = application_setup(
                args.engine.resolve() / "repositories.toml", args.repository, root
            )
            subprocess.run(["bash", str(script)], cwd=root, check=True, timeout=600)
            interpreter = root / ".venv-quality/bin/python"
            if not interpreter.is_file():
                raise ValueError("Application setup did not create its quality environment")
            return subprocess.run(
                [
                    str(interpreter),
                    "-I",
                    "-c",
                    (
                        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                        "from forge_ci.native_container import main; "
                        "raise SystemExit(main())"
                    ),
                    str(args.engine.resolve()),
                    "python",
                    "--repo",
                    str(root),
                ],
                cwd=root,
                check=False,
                timeout=1200,
            ).returncode
    if args.part != "hosted":
        return validate_part(root, args.part)
    if args.engine is None or args.repository is None or args.output is None:
        parser.error("Hosted validation requires engine, repository and output")
    engine = args.engine.resolve()
    from forge_ci.static_policy import certification_language

    registry = engine / "repositories.toml"
    if certification_language(root, registry, args.repository) == "python":
        raise ValueError("Expected native or mixed consumer")
    runtime, image = execution_policy(registry, args.repository)
    if runtime == "host":
        from forge_ci.native_dependencies import dependencies, testing_policy

        with (root / "forge-ci.toml").open("rb") as stream:
            native = tomllib.load(stream)["native"]
        if dependencies(testing_policy(native.get("testing", {})), install=True, hosted=True):
            return 1
        return validate_part(root, "native")
    return run_container(root, engine, args.output.absolute(), runtime, image)


if __name__ == "__main__":
    raise SystemExit(main())
