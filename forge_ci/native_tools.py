"""Report native tool availability without modifying the host environment."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from forge_ci.environment import is_termux, platform_tool


@dataclass(frozen=True)
class Tool:
    """A discovered native executable and its reported version."""

    name: str
    path: str | None
    version: str | None


def probe(name: str) -> Tool:
    """Resolve a tool and query its version with a bounded timeout."""
    path = platform_tool(name)
    if path is None:
        return Tool(name, None, None)
    try:
        result = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return Tool(name, path, None)
    lines = (result.stdout or result.stderr).strip().splitlines()
    return Tool(name, path, lines[0] if result.returncode == 0 and lines else None)


def doctor(language: str, *, full: bool = False, docs: bool = False) -> int:
    """Report required formatting and prospective build dependencies."""
    if language not in {"c", "cpp"}:
        raise ValueError("Unsupported native language")
    compiler_names = ("gcc", "clang") if language == "c" else ("g++", "clang++")
    names: tuple[str, ...] = (
        "clang-format",
        "clang-tidy",
        "cmake",
        "ctest",
        *compiler_names,
    )
    if docs:
        names = (*names, "doxygen")
    tools = {name: probe(name) for name in names}
    required = {"clang-format"}
    if docs:
        required.add("doxygen")
    if full:
        required.update({"clang-tidy", "cmake", "ctest"})
    for name, tool in tools.items():
        requirement = "required" if name in required else "optional"
        detail = tool.version or ("version unavailable" if tool.path else "not found")
        print(f"{name} ({requirement}): {detail}")
    failed = int(
        any(tools[name].version is None for name in required)
        or (full and not any(tools[name].version for name in compiler_names))
    )
    if failed and is_termux():
        print("Termux: check pkg policy clang clang-tools cmake make compiler-rt doxygen")
        print("CTest ships with cmake. Check clang --print-resource-dir for ABI runtime libraries.")
    return failed
