"""Repeatable native build timing without shell execution."""

import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Benchmark:
    """Wall-clock measurements in seconds."""

    samples: tuple[float, ...]
    peak_child_rss_kib: int | None = None

    @property
    def median_seconds(self) -> float:
        """Return median build duration."""
        return statistics.median(self.samples)


def benchmark(
    command: list[str],
    *,
    cwd: Path,
    prepare: list[str] | None = None,
    repeats: int = 3,
    timeout: int = 1800,
    progress: Callable[[int, str, float], None] | None = None,
) -> Benchmark:
    """Time successful builds, excluding optional preparation time."""
    if not command or repeats < 1 or timeout < 1:
        raise ValueError("Expected a command, positive repeats and timeout")
    samples: list[float] = []
    for index in range(repeats):
        if progress:
            progress(index, "RUN", 0.0)
        if prepare:
            subprocess.run(prepare, cwd=cwd, check=True, timeout=timeout, stdout=sys.stderr)
        start = time.perf_counter()
        subprocess.run(command, cwd=cwd, check=True, timeout=timeout)
        samples.append(time.perf_counter() - start)
        if progress:
            progress(index, "PASS", samples[-1])
    peak = None
    if sys.platform.startswith("linux") or sys.platform == "android":
        import resource

        peak = int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
    return Benchmark(tuple(samples), peak)
