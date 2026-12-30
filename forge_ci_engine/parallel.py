"""Construct safe pytest worker arguments without retrying failures."""

import importlib.util
import os
import platform
import sys
from pathlib import Path
from typing import Any

from forge_ci_engine.history import history
from forge_core.resources import detect


def worker_policy(settings: dict[str, Any]) -> tuple[int | None, int, str, bool, list[str]]:
    """Validate scheduling options without probing the host or starting workers."""
    maximum = settings.get("max_workers")
    memory = settings.get("worker_mib", 768)
    strategy = settings.get("distribution", "loadscope")
    compatible = settings.get("parallel", False)
    exclusive = settings.get("exclusive", [])
    if type(compatible) is not bool:
        raise ValueError("testing.parallel requires a boolean")
    if (
        type(memory) is not int
        or memory < 1
        or ("max_workers" in settings and (type(maximum) is not int or maximum < 1))
        or strategy not in ("load", "loadscope", "loadfile", "worksteal")
        or not isinstance(exclusive, list)
        or not all(isinstance(x, str) and x for x in exclusive)
    ):
        raise ValueError("Invalid worker budget, distribution or isolation configuration")
    return maximum, memory, strategy, compatible, exclusive


def allocation(
    settings: dict[str, Any], requested: str | None, isolated: bool
) -> tuple[list[str], str]:
    """Only suites declared independent may distribute tests automatically."""
    maximum, memory, strategy, compatible, exclusive = worker_policy(settings)
    explicit = None
    if requested is not None and requested != "auto":
        if not requested.isdecimal() or int(requested) < 1:
            raise ValueError("workers must be auto or a positive integer")
        explicit = int(requested)
    if maximum == 1 or explicit == 1:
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
    budget = memory
    decision = capacity.allocate(maximum, budget, explicit)
    count = decision.allocated
    reserve = decision.reserve_mib
    limits = ",".join(decision.limiting_factors)
    if count == 1:
        reasons = []
        if "unknown_thermal" in decision.limiting_factors:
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
        ) + f" limits={limits} ({capacity})"
    detail = ""
    if capacity.mobile:
        detail = f"{capacity.available_mib} MiB available, {reserve} MiB reserved, "
    return [
        "-n",
        str(count),
        "--dist",
        strategy,
    ], f"{count} workers, {budget} MiB each, {strategy}, {detail}limits={limits} {capacity}"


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
        "full-selection-v2",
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
