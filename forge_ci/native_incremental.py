"""Conservative incremental native validation policy."""

import json
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any


def requires_full_gate(paths: Sequence[str]) -> bool:
    """Require full validation unless every changed path is prose documentation."""
    if not paths:
        return True
    for name in paths:
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            return True
        if path.suffix.lower() not in {".md", ".rst"}:
            return True
        if path.parts[0] != "docs" and name not in {"README.md", "CHANGELOG.md"}:
            return True
    return False


def selected_tests(root: Path, target: Path, ctest: str, configuration: str) -> list[str]:
    """Select local tests only when every dirty input maps to a test executable."""
    try:

        def output(*args: str) -> bytes:
            return subprocess.check_output(args, cwd=root, stderr=subprocess.DEVNULL, timeout=30)

        changed = output("git", "diff", "--name-only", "--no-renames", "-z", "HEAD", "--").split(
            b"\0"
        )[:-1]
        if not changed or output("git", "ls-files", "--others", "--exclude-standard", "-z"):
            return []
        paths = {root / os.fsdecode(p) for p in changed}
        if any(
            p.suffix not in {".cc", ".c", ".cpp", ".cxx"}
            or not {"test", "tests"}.intersection(p.relative_to(root).parts)
            or not p.is_file()
            for p in paths
        ):
            return []
        reply = target / ".cmake/api/v1/reply"
        if reply.resolve() != reply:
            return []

        def read(name: str) -> dict[str, Any]:
            if Path(name).name != name or (reply / name).is_symlink():
                raise ValueError("Invalid File API reference")
            data = json.loads((reply / name).read_bytes())
            if not isinstance(data, dict):
                raise ValueError("Invalid File API object")
            return data

        index = read(sorted(reply.glob("index-*.json"))[-1].name)
        model = read(index["reply"]["codemodel-v2"]["jsonFile"])
        (config,) = [c for c in model["configurations"] if c["name"] in ("", configuration)]
        matched: set[Path] = set()
        artifacts: set[Path] = set()
        for ref in config["targets"]:
            obj = read(ref["jsonFile"])
            affected = paths & {
                (Path(model["paths"]["source"]) / s["path"]).resolve()
                for s in obj.get("sources", [])
            }
            if affected:
                if obj["type"] != "EXECUTABLE":
                    return []
                (artifact,) = obj["artifacts"]
                artifacts.add((target / artifact["path"]).resolve())
                matched.update(affected)
        if matched != paths:
            return []
        tests = json.loads(
            output(ctest, "--test-dir", str(target), "-C", configuration, "--show-only=json-v1")
        )["tests"]
        names = []
        seen = set()
        for test in tests:
            if any(p["name"] == "DEPENDS" for p in test["properties"]):
                return []
            command = Path(test["command"][0])
            if not command.is_absolute() or not command.resolve().is_relative_to(target):
                return []
            if command.resolve() in artifacts:
                names.append(test["name"])
                seen.add(command.resolve())
        return names if seen == artifacts else []
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
    ):
        return []
