"""Repeatable native build timing without shell execution."""

from dataclasses import dataclass
from pathlib import Path
import statistics
import subprocess
import time


@dataclass(frozen=True)
class Benchmark:
    """Wall-clock measurements in seconds."""

    samples: tuple[float, ...]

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
) -> Benchmark:
    """Time successful builds, excluding optional preparation time."""
    if not command or repeats < 1 or timeout < 1:
        raise ValueError("Expected a command, positive repeats and timeout")
    samples: list[float] = []
    for _ in range(repeats):
        if prepare:
            subprocess.run(prepare, cwd=cwd, check=True, timeout=timeout)
        start = time.perf_counter()
        subprocess.run(command, cwd=cwd, check=True, timeout=timeout)
        samples.append(time.perf_counter() - start)
    return Benchmark(tuple(samples))
