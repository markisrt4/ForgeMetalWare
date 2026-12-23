"""Certify the real native OCI command against a disposable mixed fixture."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

from forge_ci.native_container import container_command, execute_container


def certify_cancellation(runtime: str, name: str, probe: list[str]) -> None:
    """Interrupt a running container and require verified removal."""

    def interrupt() -> None:
        deadline = monotonic() + 20
        while monotonic() < deadline:
            result = subprocess.run(
                [runtime, "inspect", "--format", "{{.State.Running}}", name],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip() == "true":
                os.kill(os.getpid(), signal.SIGTERM)
                return
            sleep(0.1)

    worker = Thread(target=interrupt)
    worker.start()
    try:
        execute_container([*probe, "sleep", "60"], runtime, name, timeout=30)
    except KeyboardInterrupt:
        pass
    else:
        raise RuntimeError("Container cancellation was not observed")
    finally:
        worker.join()


def main() -> None:
    """Exercise both compilers, sanitizers, CTest and mount isolation."""
    runtime, engine_name, temporary = sys.argv[1:]
    engine = Path(engine_name).resolve()
    work = Path(temporary).resolve() / "forge-native-certification"
    root = work / "source"
    source = root / "native"
    target = root / "build/forge-ci"
    output = work / "output"
    source.mkdir(parents=True)
    target.mkdir(parents=True)
    output.mkdir()
    (root / ".clang-format").write_text("BasedOnStyle: LLVM\n")
    (root / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "mixed"\nprofile = "application"\n'
        '[native]\nsource_roots = ["native"]\n'
        '[native.build]\nsource_directory = "native"\n'
        '[native.matrix]\ncompilers = ["gcc", "clang"]\n'
        'sanitizers = ["none", "address", "undefined"]\n'
    )
    (source / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.20)\n"
        "project(certification LANGUAGES C CXX)\n"
        "enable_testing()\n"
        "add_executable(c_test main.c)\n"
        "add_executable(cpp_test main.cpp)\n"
        "add_test(NAME c_test COMMAND c_test)\n"
        "add_test(NAME cpp_test COMMAND cpp_test)\n"
    )
    (source / "main.c").write_text("int main(void) { return 0; }\n")
    (source / "main.cpp").write_text("int main() { return 0; }\n")
    subprocess.run(["git", "init", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    image = "localhost/forge-native-certification:local"
    name = "forge-native-certification"
    command = container_command(runtime, image, root, engine, output, target, name)
    try:
        probe = command[: command.index(image) + 1]
        subprocess.run(
            [*probe, "python3", "-P", "-c", "import forge_ci.cli; import forge_ci.consumer"],
            check=True,
            timeout=30,
        )
        if execute_container(command, runtime, name, timeout=1200):
            raise RuntimeError("Native validation failed")
        reports = list(output.rglob("forge-ci-tests.xml"))
        if len(reports) != 6:
            raise RuntimeError(f"Expected six native reports, found {len(reports)}")
        subprocess.run(
            [
                *probe,
                "sh",
                "-ec",
                (
                    "test ! -w /workspace/native; test ! -w /engine; "
                    "touch /workspace/build/forge-ci/probe; "
                    "test ! -e /var/run/docker.sock; "
                    "test ! -e /run/podman/podman.sock"
                ),
            ],
            check=True,
            timeout=30,
        )
        if execute_container([*probe, "sh", "-c", "exit 7"], runtime, name) != 7:
            raise RuntimeError("Container failure status was lost")
        try:
            execute_container([*probe, "sleep", "60"], runtime, name, timeout=3)
        except subprocess.TimeoutExpired:
            pass
        else:
            raise RuntimeError("Container timeout was not enforced")
        certify_cancellation(runtime, name, probe)
    finally:
        subprocess.run([runtime, "rm", "-f", name], check=False, timeout=30)


if __name__ == "__main__":
    main()
