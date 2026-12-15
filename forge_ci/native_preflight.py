"""Check native compiler and sanitizer link capabilities before CMake."""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from forge_ci.native_diagnostics import run_logged


def runtime_guidance(compiler: str, diagnostic: str) -> str:
    """Explain missing runtime archives without assuming the host distribution."""
    match = re.search(r"/llvm-(\d+)/", diagnostic)
    if "libclang_rt." in diagnostic:
        package = f"libclang-rt-{match[1]}-dev" if match else "libclang-rt-dev"
        return f"Install the matching Clang compiler-rt runtime (Ubuntu/Debian: {package})."
    return (
        f"Verify {compiler}, its linker, development libraries and sanitizer runtime."
    )


def probe(
    root: Path,
    compiler: str,
    sanitizer: str,
    environment: dict[str, str],
    *,
    language: str = "c",
) -> int:
    """Compile and link a minimal program using the requested sanitizer."""
    with tempfile.TemporaryDirectory(prefix="forge-native-probe-") as directory:
        target = Path(directory) / "probe"
        flags = [] if sanitizer == "none" else [f"-fsanitize={sanitizer}"]
        command = [compiler, *flags, "-x", language, "-", "-o", str(target)]
        result = subprocess.run(
            command,
            input=b"int main(void) { return 0; }\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=root,
            env=environment,
            check=False,
            timeout=30,
        )
        if result.returncode:
            diagnostic = result.stdout.decode("utf-8", errors="replace")
            message = (
                f"Native environment configuration failure: {compiler} "
                f"(sanitizer={sanitizer})\n{diagnostic}\n"
                f"{runtime_guidance(compiler, diagnostic)}"
            )
            run_logged(
                subprocess.run,
                ["printf", "%s\\n", message],
                cwd=root,
                check=False,
            )
        return result.returncode
