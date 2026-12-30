"""Command-line interface for conservative C++ forward header generation."""

import argparse
import json
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from forge_ci.optimize_apply import apply_proposals
from forge_ci.optimize_ast import scan_header
from forge_ci.optimize_benchmark import benchmark
from forge_ci.optimize_compile_db import compilation_context
from forge_ci.optimize_declarations import Declaration, render, update_header
from forge_ci.optimize_discovery import discover_candidates
from forge_ci.optimize_includes import propose_implementation_include
from forge_ci.optimize_metrics import compare
from forge_ci.optimize_validate import validate_proposals
from forge_core.diagnostics import report_exit
from forge_core.live_report import LiveReport, StageEvent
from forge_core.resources import detect


def main() -> int:
    """Preview, generate or check a module forward header."""
    parser = argparse.ArgumentParser(prog="forge-optimize")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preview", action="store_true")
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--check", action="store_true")
    modes.add_argument("--benchmark", action="store_true")
    modes.add_argument("--includes", action="store_true")
    modes.add_argument("--compare", nargs=2, type=Path)
    parser.add_argument("--apply-includes", action="store_true")
    parser.add_argument("--implementation", action="append", type=Path, default=[])
    parser.add_argument("--full-header")
    parser.add_argument("--forward-header")
    parser.add_argument("--validate-source", action="append", type=Path, default=[])
    parser.add_argument("--build-command")
    parser.add_argument("--prepare-command")
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--plain", action="store_true")
    parser.add_argument("--module")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--compiler", default="clang++")
    parser.add_argument("--compile-db", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--flag", action="append", default=[])
    parser.add_argument("headers", nargs="*", type=Path)
    args = parser.parse_args()
    if args.implementation and not args.includes:
        parser.error("--implementation requires --includes")
    if args.apply_includes and not args.includes:
        parser.error("--apply-includes requires --includes")
    if args.compare:
        try:
            metrics = compare(*args.compare)
            print(json.dumps(metrics, indent=2))
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"forge-optimize: {error}", file=sys.stderr)
            return report_exit(2, "optimize")
        return 0
    if args.includes:
        if not args.full_header or not args.forward_header or not args.headers:
            parser.error("--includes requires --full-header, --forward-header and headers")
        if bool(args.compile_db) != bool(args.validate_source):
            parser.error("Supply --compile-db and --validate-source together")
        if args.apply_includes and not args.compile_db:
            parser.error("--apply-includes requires compiler validation")
        stages = ["Include discovery", "Compiler validation and application"]
        report = LiveReport(
            plain=args.plain or not sys.stdout.isatty(),
            stages=stages,
            title="Forge Optimize",
            show_pytest=False,
        )
        stage = stages[0]
        started = time.monotonic()
        report.stage(StageEvent(stage, "RUN"))
        try:
            proposals = discover_candidates(args.headers, args.full_header, args.forward_header)
            if proposals:
                for source in sorted({p.resolve() for p in args.implementation}):
                    if args.compile_db and source not in {
                        p.resolve() for p in args.validate_source
                    }:
                        raise ValueError("Each implementation must be a validation source")
                    addition = propose_implementation_include(source, args.full_header)
                    if addition is not None:
                        proposals.append(addition)
            report.stage(StageEvent(stage, "PASS", time.monotonic() - started))
            stage = stages[1]
            started = time.monotonic()
            report.stage(StageEvent(stage, "RUN"))
            if args.apply_includes and proposals:
                apply_proposals(
                    proposals, args.compile_db, args.validate_source, compiler=args.compiler
                )
            elif args.compile_db and proposals:
                validate_proposals(
                    proposals, args.compile_db, args.validate_source, compiler=args.compiler
                )
            report.stage(
                StageEvent(
                    stage,
                    "PASS" if args.compile_db and proposals else "SKIP",
                    time.monotonic() - started,
                )
            )
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            report.stage(StageEvent(stage, "FAIL", time.monotonic() - started))
            print(f"forge-optimize: {error}", file=sys.stderr)
            return report_exit(2, "optimize")
        finally:
            report.close()
        for proposal in proposals:
            print(proposal.preview(), end="")
        status = "applied" if args.apply_includes else "no source changes"
        print(f"{len(proposals)} candidate(s); {status}", file=sys.stderr)
        return 0
    if args.benchmark:
        if not args.build_command:
            parser.error("--benchmark requires --build-command")
        stages = [f"Build {index + 1}" for index in range(args.repeats)]
        report = LiveReport(
            plain=args.plain or not sys.stdout.isatty(),
            stages=stages,
            title="Forge Optimize",
            show_pytest=False,
        )
        active = 0

        def progress(index: int, outcome: str, elapsed: float) -> None:
            nonlocal active
            active = index
            if outcome == "RUN" and report.live is not None:
                capacity = detect()
                report.capture_activity(
                    f"CPU load {capacity.load:.2f} | Available RAM {capacity.available_mib} MiB | Thermal {capacity.peak_millicelsius} mC\n".encode()
                )
            report.stage(StageEvent(stages[index], outcome, elapsed))

        try:
            result = benchmark(
                shlex.split(args.build_command),
                cwd=args.cwd,
                prepare=shlex.split(args.prepare_command) if args.prepare_command else None,
                repeats=args.repeats,
                progress=progress,
            )
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            if stages:
                report.stage(StageEvent(stages[active], "FAIL"))
            print(f"forge-optimize: {error}", file=sys.stderr)
            return report_exit(2, "optimize")
        finally:
            report.close()
        print(
            json.dumps(
                {
                    "samples": result.samples,
                    "median_seconds": result.median_seconds,
                    "peak_child_rss_kib": result.peak_child_rss_kib,
                }
            )
        )
        return 0
    if not args.module or not args.output_dir or not args.headers:
        parser.error("Header generation requires --module, --output-dir and headers")
    if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", args.module):
        parser.error("Module must be a PascalCase identifier")
    if bool(args.compile_db) != bool(args.source):
        parser.error("--compile-db and --source must be supplied together")
    output = args.output_dir / f"{args.module}Fwd.h"
    records: set[Declaration] = set()
    stage = "Forward declaration generation"
    report = LiveReport(
        plain=args.plain or not sys.stdout.isatty(),
        stages=[stage],
        title="Forge Optimize",
        show_pytest=False,
    )
    started = time.monotonic()
    report.stage(StageEvent(stage, "RUN"))
    try:
        cwd = None
        flags = args.flag
        if args.compile_db:
            cwd, inherited = compilation_context(args.compile_db, args.source)
            flags = inherited + flags
        for header in args.headers:
            if header.resolve() == output.resolve():
                raise ValueError("Generated header cannot be an input")
            records.update(scan_header(header, flags, compiler=args.compiler, cwd=cwd))
        if not records:
            raise ValueError("No supported declarations found; refusing empty output")
        content = render(records)
        changed = update_header(output, content, apply=args.apply)
        report.stage(StageEvent(stage, "PASS", time.monotonic() - started))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        report.stage(StageEvent(stage, "FAIL", time.monotonic() - started))
        print(f"forge-optimize: {error}", file=sys.stderr)
        return report_exit(2, "optimize")
    finally:
        report.close()
    if not args.apply and not args.check:
        print(content, end="")
    print(f"{output}: {'changed' if changed else 'current'}", file=sys.stderr)
    return report_exit(int(args.check and changed), "optimize")


if __name__ == "__main__":
    raise SystemExit(main())
