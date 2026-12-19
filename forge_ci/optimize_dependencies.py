"""Collect transitive dependencies using Clang's include traversal."""

import re
import subprocess
from collections import Counter
from pathlib import Path

from forge_ci.optimize_compile_db import compilation_context


def analyze_dependencies(
    database: Path, sources: list[Path], compiler: str = "clang++"
) -> dict[str, object]:
    """Report distinct headers and translation-unit fan-out."""
    fanout: Counter[str] = Counter()
    counts: dict[str, int] = {}
    for source in sorted({path.resolve() for path in sources}):
        cwd, flags = compilation_context(database, source)
        result = subprocess.run(
            [compiler, *flags, "-H", "-fsyntax-only", str(source)],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
        headers: set[str] = set()
        for line in result.stderr.splitlines():
            match = re.fullmatch(r"\.+ (.+)", line)
            if match:
                path = Path(match[1])
                headers.add(str((cwd / path).resolve()))
        counts[str(source)] = len(headers)
        fanout.update(headers)
    return {
        "headers_per_translation_unit": counts,
        "headers": [
            {"path": path, "translation_units": count}
            for path, count in sorted(fanout.items(), key=lambda item: (-item[1], item[0]))
        ],
    }
