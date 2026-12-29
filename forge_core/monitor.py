"""Optional quality stage monitoring. Sampling and aggregation belong to forge-platform."""

import json
import os
import sys
from collections.abc import Callable
from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, distribution
from threading import Event, RLock, Thread
from types import ModuleType
from typing import Any

from forge_core.archive_provenance import archive_digest
from forge_core.resources import MIB, limit, performance_api, reserve_mib, thermal_limit


def warning(temperature: float | None, available: int | None) -> str:
    if temperature is not None and temperature * 1000 >= thermal_limit():
        return "thermal limit"
    if available is not None and available < reserve_mib() * MIB:
        return "low memory"
    return ""


class SamplingSession:
    """Share availability and one diagnostic across concurrent stage launches."""

    def __init__(self) -> None:
        self.lock = RLock()
        self.backend: ModuleType | None = None
        self.unavailable = False

    def disable(self, exc: Exception) -> str:
        """Report a missing backend or lazy import only once per session."""
        with self.lock:
            if self.unavailable:
                return ""
            self.unavailable = True
            reason = str(exc) if isinstance(exc, ImportError) else type(exc).__name__
            return (
                f"Forge telemetry unavailable ({reason}). "
                "Check optional forge-platform in the active interpreter."
            )

    def resolve(self) -> tuple[ModuleType | None, str]:
        with self.lock:
            if self.unavailable:
                return None, ""
            if self.backend is None:
                try:
                    self.backend = performance_api()
                except Exception as exc:  # noqa: BLE001 - optional backend isolation
                    return None, self.disable(exc)
            return self.backend, ""


_session = SamplingSession()


class StageMonitor:
    """Sample one owned process and bound shutdown independently of its exit status."""

    def __init__(self, pid: int, *, emit: Callable[[str], None] | None = None) -> None:
        self.pid = pid
        self.emit = emit
        self.cancel = Event()
        self.summary = ""
        self.thread = Thread(target=self.collect, daemon=True)

    def start(self) -> None:
        """Start optional sampling without blocking the command on platform discovery."""
        if os.getenv("FORGE_TELEMETRY") != "0" and not _session.unavailable:
            try:
                self.thread.start()
            except RuntimeError:
                return

    def finish(self) -> str:
        """Request cancellation and return the observed summary within one second."""
        self.cancel.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=1.0)
            if self.thread.is_alive():
                return "Forge telemetry unavailable (shutdown timeout)"
        return self.summary

    def collect(self) -> None:
        try:
            api, self.summary = _session.resolve()
            if api is None:
                return
            backend = api.LinuxPerformanceBackend()
            provenance: dict[str, Any] = {"backend": "forge-platform"}
            try:
                installed = distribution("forge-platform")
                provenance["version"] = installed.version
                direct = json.loads(installed.read_text("direct_url.json") or "{}")
                vcs = direct.get("vcs_info", {})
                revision = vcs.get("commit_id")
                if isinstance(revision, str):
                    provenance["revision"] = revision
                digest = archive_digest(direct.get("archive_info"))
                if digest:
                    provenance["archive_sha256"] = digest
            except (PackageNotFoundError, OSError, ValueError, AttributeError):
                pass
            previous = None

            def capture() -> Any:
                nonlocal previous
                sample = backend.snapshot(self.pid, categories=api.ALL_CATEGORIES)
                if sample.schema_version != 1:
                    raise ValueError("Unsupported performance snapshot schema")
                bounds = api.resource_bounds(sample)
                delta = api.difference(previous, sample) if previous else None
                previous = sample
                temperature = sample.thermal.maximum_celsius
                live = {
                    "schema": 1,
                    **provenance,
                    "effective_cpus": bounds.effective_cpus,
                    "swap_free_bytes": bounds.swap_free_bytes,
                    "memory_pressure_avg10": bounds.memory_pressure_avg10,
                    "temperature_c": temperature,
                    "available_bytes": bounds.available_bytes,
                    "tree_rss_bytes": sample.tree.summed_rss_bytes if sample.tree else None,
                    "tree_cpu_percent": delta.tree.cpu_percent if delta and delta.tree else None,
                    "warning": warning(temperature, bounds.available_bytes),
                }
                if not self.cancel.is_set():
                    message = "Forge live " + json.dumps(live)
                    if self.emit is not None:
                        self.emit(message)
                    else:
                        print(message, file=sys.stderr, flush=True)
                return sample

            config = api.SamplingConfig(limit("FORGE_SAMPLE_SECONDS", 5), None, 0)
            report = api.sample_periodically(capture, config, cancel=self.cancel)
            if report.schema_version != 1:
                raise ValueError("Unsupported performance report schema")
            self.summary = "Forge peaks " + json.dumps(
                {**asdict(report), "provenance": provenance}, sort_keys=True
            )
        except ImportError as exc:
            self.summary = _session.disable(exc)
        except Exception as exc:  # noqa: BLE001
            # Optional telemetry must never change a stage result.
            self.summary = f"Forge telemetry unavailable ({type(exc).__name__})"
