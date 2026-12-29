"""Construct safe pytest worker arguments without retrying failures."""

import importlib.util
import os
import platform
import sys
from pathlib import Path
from typing import Any

from forge_ci_engine.history import history
from forge_core.resources import detect, reserve_mib


def allocation(
    settings: dict[str, Any], requested: str | None, isolated: bool
) -> tuple[list[str], str]:
    """Only suites declared independent may distribute tests automatically."""
    maximum = settings.get("max_workers", 8)
    memory = settings.get("worker_mib", 768)
    strategy = settings.get("distribution", "loadscope")
    compatible = settings.get("parallel", False)
    exclusive = settings.get("exclusive", [])
    if (
        any(type(x) is not int or x < 1 for x in (maximum, memory))
        or type(compatible) is not bool
        or strategy not in ("load", "loadscope", "loadfile", "worksteal")
        or not isinstance(exclusive, list)
        or not all(isinstance(x, str) and x for x in exclusive)
    ):
        raise ValueError("Invalid worker budget, distribution or isolation configuration")
    if requested is not None and requested != "auto":
        if not requested.isdecimal() or int(requested) < 1:
            raise ValueError("workers must be auto or a positive integer")
        maximum = min(maximum, int(requested))
    if maximum == 1:
        return [], "serial: requested or configured worker limit is one"
    if isolated:
        return (
            [],
            "serial: GUI, live reporting or forwarded pytest options require isolation",
        )
    if exclusive:
        return [], "serial: exclusive resources configured"
    if not compatible:
        return [], "serial: repository has not declared [testing] parallel = true"
    if os.getenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD") or importlib.util.find_spec("xdist") is None:
        return [], "serial: pytest-xdist unavailable"
    capacity = detect()
    reserve = reserve_mib()
    # Keep pytest process overhead and the mobile xdist ceiling local to Python.
    budget = max(memory, 768) if capacity.mobile else memory
    count = capacity.workers(min(maximum, 2) if capacity.mobile else maximum, budget)
    explicit = requested is not None and requested != "auto"
    if explicit and not (capacity.hot or capacity.pressure or capacity.restricted):
        cpu = min(capacity.logical, capacity.affinity)
        quota = int(capacity.quota) if capacity.quota is not None else cpu
        if capacity.available_mib is not None and capacity.available_mib >= reserve:
            count = max(1, min(maximum, cpu, quota))
            if count > 1:
                return ["-n", str(count), "--dist", strategy], (
                    f"{count} workers, explicit allocation, {strategy}; {capacity}"
                )
    if count == 1:
        reasons = []
        if capacity.mobile and capacity.peak_millicelsius is None:
            reasons.append("no usable mobile thermal readings")
        if capacity.hot:
            reasons.append("thermal limit reached")
        if capacity.pressure:
            reasons.append("memory pressure")
        if capacity.restricted:
            reasons.append("nested worker or restricted platform")
        if capacity.available_mib is None or capacity.available_mib < reserve + 2 * budget:
            reasons.append(f"insufficient available memory (need {reserve + 2 * budget} MiB)")
        return [], "serial: " + (
            ", ".join(reasons) or "CPU, affinity, load or quota limit"
        ) + f" ({capacity})"
    detail = ""
    if capacity.mobile:
        detail = f"mobile cap 2, {capacity.available_mib} MiB available, {reserve} MiB reserved, "
    return [
        "-n",
        str(count),
        "--dist",
        strategy,
    ], f"{count} workers, {budget} MiB each, {strategy}, {detail}{capacity}"


def schedule(
    root: Path,
    settings: dict[str, Any],
    requested: str | None,
    isolated: bool,
    observe: bool,
    suite: str,
    discovery: str,
) -> tuple[list[str], str, tuple[list[str], int] | None]:
    """Apply measured preferences within the current safety budget."""
    options, reason = allocation(settings, requested, isolated)
    if not observe or not settings.get("parallel") or settings.get("exclusive"):
        return options, reason, None
    selection = [
        suite,
        str(settings.get("distribution", "loadscope")),
        discovery,
        sys.version,
        platform.machine(),
        platform.system(),
    ]
    count = int(options[1]) if options else 1
    if options and requested in (None, "auto"):
        preferred = history(root, selection, count)
        if preferred < count:
            reason += f"; faster historical allocation: {preferred}"
            count = preferred
            if count == 1:
                options = []
            else:
                options[1] = str(count)
    return options, reason, (selection, count)
