"""Bound process fan-out by the tightest observable host constraint."""

import os
import re
import sys
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from threading import Lock
from types import ModuleType

MIB = 1024**2
THREAD_LIMITS = (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)


def read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def number(path: Path) -> int | None:
    value = read(path)
    return int(value) if value.isdecimal() else None


@dataclass(frozen=True)
class Capacity:
    logical: int
    affinity: int
    physical: int | None
    quota: float | None
    available_mib: int | None
    swap_mib: int
    load: float
    pressure: bool
    hot: bool
    restricted: bool
    mobile: bool = False
    peak_millicelsius: int | None = None
    peak_zone: str | None = None
    excluded_trip: str | None = None
    source: str = "standalone"

    def workers(self, maximum: int | None = None, memory: int = 768) -> int:
        """Bound a caller's requested fan-out by the observed capacity."""
        return self.allocate(maximum, memory).allocated

    def allocate(
        self,
        configured: int | None,
        memory_mib: int,
        requested: int | None = None,
        *,
        work_items: int | None = None,
    ) -> "Allocation":
        """Apply all safety bounds to one workload and explain the tightest limits."""
        reserve = reserve_mib()
        limits = {"logical": self.logical, "affinity": self.affinity}
        if requested is not None:
            limits["requested"] = requested
        if configured is not None:
            limits["configured"] = configured
        if work_items is not None:
            limits["work_items"] = work_items
        if self.physical:
            limits["physical"] = self.physical
        if self.quota is not None:
            limits["quota"] = max(1, int(self.quota))
        if self.load >= min(self.logical, self.affinity):
            cpu = min(self.logical, self.affinity, self.physical or self.logical)
            limits["load"] = max(1, cpu // 2)
        if self.available_mib is None:
            limits["unknown_memory"] = 1
        else:
            limits["memory"] = max(1, (self.available_mib - reserve) // memory_mib)
        if self.mobile and (self.peak_millicelsius is None or self.peak_millicelsius <= 0):
            limits["unknown_thermal"] = 1
        if self.hot:
            limits["thermal"] = 1
        if self.pressure:
            limits["pressure"] = 1
        if self.restricted:
            limits["restricted"] = 1
        allocated = max(1, min(limits.values()))
        factors = tuple(key for key, bound in limits.items() if bound <= allocated)
        return Allocation(requested, configured, allocated, memory_mib, reserve, self, factors)


@dataclass(frozen=True)
class Allocation:
    """A serializable scheduling decision bound to its capacity snapshot."""

    requested: int | None
    configured: int | None
    allocated: int
    memory_mib: int
    reserve_mib: int
    capacity: Capacity
    limiting_factors: tuple[str, ...]


def _paired_trips(readings: list[tuple[str, str, int]]) -> set[str]:
    """Recognize the paired Android threshold signature only with both CPU clusters."""
    trips = sorted((kind, value) for _, kind, value in readings if kind.startswith("cpu-hw-trip-"))
    if trips != [("cpu-hw-trip-0", 105000), ("cpu-hw-trip-1", 105000)]:
        return set()
    clusters = {
        match[1]
        for _, kind, value in readings
        if (match := re.fullmatch(r"cpu-([01])-[0-9]+-[0-9]+", kind)) and 10000 <= value < 85000
    }
    if clusters != {"0", "1"}:
        return set()
    return {f"{kind}:{value}" for kind, value in trips}


def detect(proc: Path = Path("/proc"), sysfs: Path = Path("/sys")) -> Capacity:
    """Read Linux telemetry without requiring privileged access."""
    if (
        proc == Path("/proc")
        and sysfs == Path("/sys")
        and "FORGE_FIXED_THERMAL_READING" not in os.environ
    ):
        try:
            return platform_capacity()
        except (ImportError, AttributeError, OSError, ValueError, TypeError, RuntimeError):
            pass
    logical = os.cpu_count() or 1
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = logical
    cores = set()
    for block in read(proc / "cpuinfo").split("\n\n"):
        fields = {
            k.strip(): v.strip()
            for line in block.splitlines()
            for k, sep, v in [line.partition(":")]
            if sep
        }
        if "core id" in fields:
            cores.add((fields.get("physical id"), fields["core id"]))
    info = {
        p[0].rstrip(":"): int(p[1]) // 1024
        for line in read(proc / "meminfo").splitlines()
        if len(p := line.split()) >= 2 and p[1].isdigit()
    }
    memory = info.get("MemAvailable")
    quotas = []
    base = sysfs / "fs/cgroup"
    groups = {base}
    for line in read(proc / "self/cgroup").splitlines():
        if line.startswith("0::/") and ".." not in Path(line[3:]).parts:
            group = base / line[4:].lstrip("/")
            groups.update(p for p in (group, *group.parents) if p.is_relative_to(base))
    for group in groups:
        pair = read(group / "cpu.max").split()
        if len(pair) == 2 and all(i.isdecimal() for i in pair) and int(pair[1]):
            quotas.append(int(pair[0]) / int(pair[1]))
        for limit, usage in [
            ("memory.max", "memory.current"),
            ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes"),
        ]:
            cap, used = number(group / limit), number(group / usage)
            if cap is not None and used is not None:
                remaining = max(0, cap - used) // MIB
                memory = min(memory, remaining) if memory is not None else remaining
    q, t = number(base / "cpu/cpu.cfs_quota_us"), number(base / "cpu/cpu.cfs_period_us")
    if q is not None and t:
        quotas.append(q / t)
    try:
        load = os.getloadavg()[0]
    except (AttributeError, OSError):
        load = 0.0
    try:
        pressure = float(read(proc / "pressure/memory").split("avg10=")[1].split()[0]) >= 10
    except (ValueError, IndexError):
        pressure = False
    mobile = is_mobile()
    # Retain the conservative cutoff across all readable thermal zones.
    peak: int | None = None
    peak_zone: str | None = None
    excluded: list[str] = []
    readings = []
    for sensor in sorted((sysfs / "class/thermal").glob("thermal_zone*/temp")):
        value = number(sensor)
        if value is not None and value > 0:
            readings.append((sensor.parent.name, read(sensor.parent / "type"), value))
    configured = os.getenv("FORGE_FIXED_THERMAL_READING")
    automatic = configured is None and mobile
    fixed = (
        _paired_trips(readings)
        if automatic
        else {entry.strip() for entry in (configured or "").split(",") if entry.strip()}
    )
    for zone, kind, value in readings:
        if (
            mobile
            and kind.startswith("cpu-hw-trip-")
            and kind.removeprefix("cpu-hw-trip-").isdecimal()
            and f"{kind}:{value}" in fixed
        ):
            fixed.remove(f"{kind}:{value}")
            source = "auto" if automatic else "manual"
            excluded.append(f"{zone} ({kind}) at {value} mC ({source})")
            continue
        if peak is not None and value <= peak:
            continue
        peak = value
        kind = kind[:48]
        peak_zone = f"{zone} ({kind or 'unknown'})"
    hot = peak is not None and peak >= thermal_limit()
    return Capacity(
        logical,
        affinity,
        len(cores) or None,
        min(quotas, default=None),
        memory,
        info.get("SwapFree", 0),
        load,
        pressure,
        hot,
        restricted_worker(),
        mobile,
        peak,
        peak_zone,
        ", ".join(excluded) or None,
    )


def limit(name: str, default: int) -> int:
    value = os.getenv(name, "")
    if len(value) <= 8 and value.isascii() and value.isdecimal():
        return int(value) or default
    return default


def reserve_mib() -> int:
    return limit("FORGE_MEMORY_RESERVE_MIB", 512)


def thermal_limit() -> int:
    return limit("FORGE_THERMAL_LIMIT_C", 85) * 1000


_probe_lock = Lock()


@cache
def _probe_performance() -> ModuleType | str:
    """Cache capability discovery, including absence, for this interpreter."""
    from importlib import import_module

    try:
        api = import_module("forge_platform.performance")
        required = (
            "LinuxPerformanceBackend",
            "resource_bounds",
            "difference",
            "SamplingConfig",
            "sample_periodically",
        )
        missing = [name for name in required if not callable(getattr(api, name, None))]
        if missing or not hasattr(api, "ALL_CATEGORIES"):
            return "Incompatible forge-platform performance API"
        return api
    except ImportError as exc:
        return f"{type(exc).__name__}: {exc.name or 'forge_platform.performance'}"


def performance_api() -> ModuleType:
    """Share the optional backend between resource discovery and stage samplers."""
    with _probe_lock:
        result = _probe_performance()
    if isinstance(result, str):
        raise ImportError(result)  # noqa: TRY004 - cached backend import failure
    return result


def platform_capacity() -> Capacity:
    api = performance_api()
    sample = api.LinuxPerformanceBackend().snapshot()
    bounds = api.resource_bounds(sample)
    logical = sample.cpu.logical_count or os.cpu_count() or 1
    sensor = max(sample.thermal.sensors, key=lambda s: s.temperature_celsius, default=None)
    peak = round(sensor.temperature_celsius * 1000) if sensor else None
    available = bounds.available_bytes
    return Capacity(
        logical,
        sample.cpu.affinity_count or logical,
        bounds.physical_cores,
        bounds.effective_cpus,
        available // MIB if available is not None else None,
        (bounds.swap_free_bytes or 0) // MIB,
        sample.load.one if sample.load else 0.0,
        (bounds.memory_pressure_avg10 or 0) >= 10,
        peak is not None and peak >= thermal_limit(),
        restricted_worker(),
        is_mobile(),
        peak,
        sensor.zone if sensor else None,
        source="forge-platform",
    )


def restricted_worker() -> bool:
    return sys.platform in {"emscripten", "wasi"} or bool(
        os.getenv("PYTEST_XDIST_WORKER") or os.getenv("FORGE_NESTED_WORKER")
    )


def limit_nested(environment: dict[str, str], workers: int, *, pytest: bool = False) -> None:
    """Give each concurrent child one slot. xdist already marks its own workers."""
    if workers <= 1:
        return
    if not pytest:
        environment["FORGE_NESTED_WORKER"] = "1"
    for key in (
        *THREAD_LIMITS,
        "CMAKE_BUILD_PARALLEL_LEVEL",
        "CTEST_PARALLEL_LEVEL",
    ):
        environment[key] = "1"


def is_mobile() -> bool:
    return (
        sys.platform == "android"
        or bool(os.getenv("TERMUX_VERSION"))
        or os.getenv("PREFIX", "").endswith("/com.termux/files/usr")
    )
