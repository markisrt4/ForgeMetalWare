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


def selected_tests(
    root: Path, target: Path, tests: list[dict[str, Any]], configuration: str, source: Path
) -> list[str]:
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
            or p.resolve() != p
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
            if (reply / name).stat().st_mtime_ns > index_path.stat().st_mtime_ns:
                raise ValueError("File API reply changed after configuration")
            data = json.loads((reply / name).read_bytes())
            if not isinstance(data, dict):
                raise ValueError("Invalid File API object")  # noqa: TRY004 - invalid metadata
            return data

        query = target / ".cmake/api/v1/query/codemodel-v2"
        (index_path,) = reply.glob("index-*.json")
        stamp = (target / ".forge-toolchain").stat().st_mtime_ns
        configured = query.stat().st_mtime_ns
        if not configured <= index_path.stat().st_mtime_ns <= stamp:
            return []
        if any(p.stat().st_mtime_ns > configured for p in paths):
            return []
        if any(
            p.stat().st_mtime_ns > stamp or p.is_symlink()
            for p in target.rglob("CTestTestfile.cmake")
        ):
            return []
        index = read(index_path.name)
        model = read(index["reply"]["codemodel-v2"]["jsonFile"])
        if model["paths"] != {"source": str(source), "build": str(target)}:
            return []
        (config,) = [c for c in model["configurations"] if c["name"] in ("", configuration)]
        matched: set[Path] = set()
        affected_ids: set[str] = set()
        dependencies: set[str] = set()
        executables: set[Path] = set()
        artifacts: set[Path] = set()
        for ref in config["targets"]:
            obj = read(ref["jsonFile"])
            if obj["id"] != ref["id"]:
                return []
            dependencies.update(dep["id"] for dep in obj.get("dependencies", []))
            if obj["type"] == "EXECUTABLE":
                (artifact,) = obj["artifacts"]
                executables.add((target / artifact["path"]).resolve())
            affected = paths & {
                (Path(model["paths"]["source"]) / s["path"]).resolve()
                for s in obj.get("sources", [])
            }
            if affected:
                if obj["type"] != "EXECUTABLE":
                    return []
                (artifact,) = obj["artifacts"]
                binary = (target / artifact["path"]).resolve()
                latest = max(p.stat().st_mtime_ns for p in affected)
                if not latest <= binary.stat().st_mtime_ns <= stamp:
                    return []
                affected_ids.add(obj["id"])
                artifacts.add(binary)
                matched.update(affected)
        if matched != paths or affected_ids & dependencies:
            return []
        names = []
        seen = set()
        for test in tests:
            if any(
                p["name"] == "DEPENDS" or p["name"].startswith("FIXTURES_")
                for p in test["properties"]
            ):
                return []
            if test["state"] != "available":
                return []
            command = Path(test["command"][0])
            if not command.is_absolute() or not command.resolve().is_relative_to(target):
                return []
            if command.resolve() not in executables:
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
