"""Bound process fan-out by the tightest observable host constraint."""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

MIB = 1024**2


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

    def workers(self, maximum: int = 8, memory: int = 768) -> int:
        """Reserve memory for the controller and avoid parallelism under pressure."""
        if self.excluded_trip and self.peak_millicelsius is None:
            return 1
        if self.hot or self.pressure or self.restricted or self.available_mib is None:
            return 1
        if self.mobile:
            maximum = min(maximum, 2)
            memory = max(memory, 768)
        cpu = min(self.logical, self.affinity, self.physical or self.logical)
        if self.load >= min(self.logical, self.affinity):
            cpu = max(1, cpu // 2)
        return max(
            1,
            min(
                maximum,
                cpu,
                int(self.quota) if self.quota is not None else cpu,
                (self.available_mib - 512) // memory,
            ),
        )


def detect(proc: Path = Path("/proc"), sysfs: Path = Path("/sys")) -> Capacity:
    """Read Linux telemetry without requiring privileged access."""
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
        pressure = (
            float(read(proc / "pressure/memory").split("avg10=")[1].split()[0]) >= 10
        )
    except (ValueError, IndexError):
        pressure = False
    mobile = (
        sys.platform == "android"
        or bool(os.getenv("TERMUX_VERSION"))
        or os.getenv("PREFIX", "").endswith("/com.termux/files/usr")
    )
    # Retain the conservative cutoff across all readable thermal zones.
    peak: int | None = None
    peak_zone: str | None = None
    excluded: list[str] = []
    configured = os.getenv("FORGE_FIXED_THERMAL_READING", "")
    fixed = {entry.strip() for entry in configured.split(",") if entry.strip()}
    for sensor in sorted((sysfs / "class/thermal").glob("thermal_zone*/temp")):
        value = number(sensor)
        if value is None or value <= 0:
            continue
        kind = read(sensor.parent / "type")
        # A trip channel may expose a fixed threshold. Never infer this from
        # temperature alone or from the kernel's unstable zone numbering.
        if (
            mobile
            and kind.startswith("cpu-hw-trip-")
            and kind.removeprefix("cpu-hw-trip-").isdecimal()
            and f"{kind}:{value}" in fixed
        ):
            fixed.remove(f"{kind}:{value}")
            excluded.append(f"{sensor.parent.name} ({kind}) at {value} mC")
            continue
        if peak is not None and value <= peak:
            continue
        peak = value
        kind = kind[:48]
        peak_zone = f"{sensor.parent.name} ({kind or 'unknown'})"
    hot = peak is not None and peak >= 85000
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
        sys.platform in {"emscripten", "wasi"}
        or bool(os.getenv("PYTEST_XDIST_WORKER")),
        mobile,
        peak,
        peak_zone,
        ", ".join(excluded) or None,
    )
