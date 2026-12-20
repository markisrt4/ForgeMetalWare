"""Read-only native compilation evidence analysis."""

import json
import math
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
