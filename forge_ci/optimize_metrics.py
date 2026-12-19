"""Read-only native compilation evidence analysis."""

import json
import math
from collections import Counter
from pathlib import Path


def compare(before: Path, after: Path) -> dict[str, float]:
    """Compare positive finite median build durations."""
    old = float(json.loads(before.read_text())["median_seconds"])
    new = float(json.loads(after.read_text())["median_seconds"])
    if not all(math.isfinite(value) and value > 0 for value in (old, new)):
        raise ValueError("Expected positive finite benchmark medians")
    return {
        "before_seconds": old,
        "after_seconds": new,
        "saved_seconds": old - new,
        "reduction_percent": 100 * (old - new) / old,
        "speedup": old / new,
    }


def analyze_traces(paths: list[Path]) -> dict[str, object]:
    """Aggregate observed Source events; nested durations are inclusive."""
    fanout: Counter[str] = Counter()
    duration: Counter[str] = Counter()
    counts: dict[str, int] = {}
    for path in sorted(set(p.resolve() for p in paths)):
        observed: set[str] = set()
        for event in json.loads(path.read_text())["traceEvents"]:
            if event.get("name") != "Source" or event.get("ph") != "X":
                continue
            header = event.get("args", {}).get("detail")
            elapsed = event.get("dur")
            if isinstance(header, str) and isinstance(elapsed, (int, float)) and elapsed >= 0:
                observed.add(header)
                duration[header] += elapsed
        fanout.update(observed)
        counts[str(path)] = len(observed)
    return {
        "observed_headers_per_trace": counts,
        "headers": [
            {"path": header, "trace_count": count, "inclusive_microseconds": duration[header]}
            for header, count in sorted(fanout.items(), key=lambda item: (-item[1], item[0]))
        ],
    }
