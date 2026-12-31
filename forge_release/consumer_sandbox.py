"""Read immutable consumer sources and run an offline, disposable qualification."""

import os
import platform
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

from forge_core.containers import execute_container, isolated_command
from forge_core.ecosystem import Record
from forge_release.artifact_metadata import declarations, local_record
from forge_release.contracts import name, table
from forge_release.registry import execution_policy, repository_entry, valid_repository

WORKER = Path(__file__).with_name("consumer_worker.py")


def environment(registry: Path, key: str, plan: Record) -> Record:
    """Require a pinned toolchain and an explicit package overlay per consumer."""
    runtime, image = execution_policy(registry, key)
    if runtime == "host":
        raise ValueError("Candidate qualification requires a pinned offline container")
    entry = repository_entry(registry, key)
    overlay = table(entry.get("candidate"), "candidate", "artifact package", "graphics")
    file = declarations(plan)[name(overlay["artifact"], "artifact")]
    if not file.endswith((".tar.gz", ".whl")) or type(overlay.get("graphics", False)) is not bool:
        raise ValueError("Expected a candidate wheel or SDK and boolean graphics policy")
    return dict(
        runtime=runtime,
        image=image,
        system=platform.system(),
        machine=platform.machine(),
        kernel=platform.release(),
        worker=local_record(WORKER, "worker")["sha256"],
        package=name(overlay["package"], "package"),
        graphics=overlay.get("graphics", False),
        file=file,
    )


def fetch(repository: str, revision: str, source: Path) -> None:
    """Fetch one Git object graph without checkout, hooks, submodules or saved credentials."""
    if not valid_repository(repository) or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Invalid downstream revision")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    for args in (
        ["init", "--bare", "--template=", str(source)],
        [
            "-C",
            str(source),
            "-c",
            "credential.helper=!gh auth git-credential",
            "fetch",
            "--depth=1",
            "--no-tags",
            "--no-recurse-submodules",
            f"https://github.com/{repository}.git",
            f"{revision}:refs/heads/candidate",
        ],
    ):
        subprocess.run(
            ["git", *args],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=180,
        )


def qualify(consumer: Record, assets: Path) -> int:
    """Expose only read-only inputs. No original worktree or user state enters the image."""
    env = consumer["environment"]
    runtime = env["runtime"]
    label = "forge-consumer-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "source"
        fetch(consumer["repository"], consumer["revision"], source)
        command = isolated_command(runtime, label)
        for path, target in ((source, "/source"), (assets, "/assets"), (WORKER, "/worker.py")):
            if path.resolve() != path or any(c in str(path) for c in ',\n"'):
                raise ValueError("Unsafe consumer mount")
            command.extend(["--mount", f"type=bind,src={path},dst={target},readonly"])
        command.extend(
            [
                "--tmpfs",
                "/work:rw,exec,nosuid,nodev,size=3g,mode=1777",
                "--env",
                "HOME=/work",
                "--env",
                "PIP_NO_INDEX=1",
                "--workdir",
                "/work",
                "--entrypoint",
                "python3",
                env["image"],
                "-I",
                "/worker.py",
                consumer["repository"],
                consumer["revision"],
                env["file"],
                env["package"],
                str(int(env["graphics"])),
            ]
        )
        return execute_container(command, runtime, label, quiet=True)
