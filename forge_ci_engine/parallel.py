"""Construct safe pytest worker arguments without retrying failures."""

import importlib.util
import os
from typing import Any

from forge_core.resources import detect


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
        raise ValueError(
            "Invalid worker budget, distribution or isolation configuration"
        )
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
    if (
        os.getenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD")
        or importlib.util.find_spec("xdist") is None
    ):
        return [], "serial: pytest-xdist unavailable"
    capacity = detect()
    count = capacity.workers(maximum, memory)
    return (
        ["-n", str(count), "--dist", strategy] if count > 1 else []
    ), f"{count} worker(s), {memory} MiB each, {capacity}"
