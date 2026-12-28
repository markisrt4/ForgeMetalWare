"""Reconcile policy-managed repository assets."""

import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any

from forge_ci.maintenance_inventory import describe
from forge_ci.maintenance_paths import inventory, regular
from forge_ci.policy import TOOL_VERSIONS

POLICY = "forge-maintenance.toml"


def reconcile(root: Path, config: dict[str, Any]) -> None:
    """Refresh only declared tracked assets, preserving Markdown hard breaks."""
    from forge_ci_engine.source_scope import configured_scope

    files = inventory(root) & {str(p) for p in configured_scope(root).files}

    def target(name: str) -> Path:
        if name not in files or name == POLICY:
            raise ValueError(f"Unmanaged target {name} ({describe(root, name)})")
        return regular(root, name)

    for name, spec in config["managed"].items():
        if (
            not isinstance(spec, dict)
            or set(spec) != {"source", "previous"}
            or not isinstance(spec["source"], str)
        ):
            raise ValueError("Expected managed source and previous SHA256")
        path = target(name)
        data = target(spec["source"]).read_bytes()
        original = path.read_bytes()
        if data != original:
            if hashlib.sha256(original).hexdigest() != spec["previous"]:
                raise ValueError(f"Unrecognized managed content {name}")
            path.write_bytes(data)
    for name in config["documents"]:
        path = target(name)
        text = path.read_bytes().decode()

        def trim(match: re.Match[str], filename: str = name) -> str:
            return "  " if filename.endswith(".md") and match[0].endswith("  ") else ""

        text = re.sub(
            r"[ \t]+(?=\r?$)",
            trim,
            text,
            flags=re.MULTILINE,
        )
        path.write_bytes((text.rstrip("\r\n") + ("\r\n" if "\r\n" in text else "\n")).encode())
    for name, enabled in config["executable"].items():
        if type(enabled) is not bool:
            raise ValueError("Expected executable boolean")
        target(name).chmod(0o755 if enabled else 0o644)
    for name in config["doxygen"]:
        from forge_ci.environment import platform_tool

        executable = platform_tool("doxygen")
        if not executable or name.startswith("-"):
            raise ValueError("Missing Doxygen or invalid configuration filename")
        path = target(name)
        version = (
            subprocess.check_output([executable, "--version"], text=True, timeout=15)
            .partition(" ")[0]
            .strip()
        )
        if version != TOOL_VERSIONS["doxygen"]:
            raise ValueError(f"Unexpected Doxygen {version}")
        if not path.read_text().startswith(f"# Doxyfile {version}"):
            subprocess.run([executable, "-u", name], cwd=root, check=True)
