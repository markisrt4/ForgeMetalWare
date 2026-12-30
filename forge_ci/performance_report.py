"""Inspect retained validation performance without running validation."""

import argparse
import json
from pathlib import Path
from typing import Any

from forge_core.diagnostic_store import DiagnosticStore
from forge_core.lifecycle import operation_lines
from forge_core.redaction import sanitize


def render(executions: list[dict[str, Any]]) -> str:
    """Present sampled stage measurements with explicit coverage limitations."""
    lines = ["Retained validation performance"]
    for execution in executions:
        lines.append(
            f"{execution.get('adapter', 'unknown')} | "
            f"{execution.get('revision') or 'unknown'} | status {execution.get('status')}"
        )
        performance = execution.get("performance") or {}
        if "seconds" in execution:
            lines.append(f"  {execution.get('outcome', '')} · {execution['seconds']:.2f}s")
        if progress := execution.get("progress"):
            lines.append(f"  Stages completed: {progress['completed']}/{progress['total']}")
        for result in execution.get("stages") or []:
            if isinstance(result, dict) and isinstance(result.get("seconds"), (int, float)):
                lines.append(
                    f"  {result.get('outcome', '')} {result.get('name', '')} · {result['seconds']:.2f}s"
                )
        lines.extend(operation_lines(performance.get("observations") or []))
        stages = performance.get("stages") or {}
        if not stages:
            lines.append("  No retained performance observations")
        for name, stage in stages.items():
            samples = stage.get("samples", 0)
            intervals = stage.get("sample_intervals")
            partial = stage.get("partial_tree_intervals", 0)
            coverage = f"{partial}/{intervals}" if intervals is not None else f"{partial}/unknown"
            lines.append(f"  {name}: {samples} samples; partial tree intervals {coverage}")
            cpu = stage.get("utilization", {}).get("tree_cpu", {})
            if cpu:
                lines.append(
                    f"    Sampled tree CPU: {cpu['average_percent']:.1f}% average, "
                    f"{cpu['peak_percent']:.1f}% peak"
                )
            else:
                lines.append("    Sampled tree CPU: unavailable")
            rss = stage.get("sampled_extrema", {}).get("tree_summed_rss_bytes")
            if rss is not None:
                lines.append(f"    Peak summed tree RSS: {rss / 1024**2:.1f} MiB")
    lines.append("Sampled CPU may omit short-lived processes; RSS is not unique memory.")
    return sanitize("\n".join(lines))


def main() -> int:
    """Read the current worktree's retained execution history."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--last", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    executions = DiagnosticStore(Path.cwd()).history()["executions"]
    if args.last:
        executions = executions[-1:]
    print(json.dumps(executions, indent=2) if args.json else render(executions))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
