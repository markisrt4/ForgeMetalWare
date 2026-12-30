"""Expand native quality configurations and execute their stages."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from forge_ci.environment import is_termux, platform_tool
from forge_ci.native_build import build
from forge_ci.native_diagnostics import observe, progress
from forge_ci.native_policy import build_directory, expand
from forge_ci.native_quality import analyze, test_native

__all__ = ["expand", "run"]


def _normalize_driver_plan(plan: str) -> str:
    """Normalize only the random stdin intermediate object used by Clang."""
    matches = re.findall(r'"-o" "([^"\n]*/--[0-9a-f]{6}(?:[0-9a-f]{2})?\.o)"', plan)
    if len(matches) != 1:
        return plan
    token = f'"{matches[0]}"'
    if plan.count(token) != 2:
        return plan
    return plan.replace(token, '"<forge-stdin-object>"')


def _equivalent_termux_compilers() -> bool:
    """Recognize native Clang aliases only when both driver plans agree."""
    if not is_termux() or any(
        os.environ.get(name)
        for name in ("CMAKE_TOOLCHAIN_FILE", "CC", "CXX", "CFLAGS", "CXXFLAGS", "LDFLAGS")
    ):
        return False
    for left, right, language in (("gcc", "clang", "c"), ("g++", "clang++", "c++")):
        first, second = platform_tool(left), platform_tool(right)
        if not first or not second:
            return False
        try:
            if not Path(first).samefile(second):
                return False
            plans = [
                subprocess.run(
                    [driver, "-###", "-x", language, "-", "-o", os.devnull],
                    input="",
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                for driver in (first, second)
            ]
        except (OSError, subprocess.TimeoutExpired):
            return False
        if any(plan.returncode or not plan.stderr for plan in plans):
            return False
        if plans[0].stdout != plans[1].stdout or _normalize_driver_plan(
            plans[0].stderr
        ) != _normalize_driver_plan(plans[1].stderr):
            return False
    return True


def run(
    root: Path,
    roots: list[str],
    variants: list[dict[str, Any]],
    action: str,
    *,
    smart: bool = False,
    clean: bool = False,
    changed: bool = False,
    filters: dict[str, str] | None = None,
    listing: bool = False,
    mandatory: bool = False,
) -> int:
    """Run each variant sequentially and report its result."""
    if mandatory and (changed or filters or listing or not variants or action != "validate"):
        raise ValueError("Mandatory native matrix must build and run every variant")
    clean = clean or mandatory
    failed = False
    counts = observe("matrix", planned=len(variants), executed=0, equivalent=0, failed=0)
    aliases = (
        not mandatory
        and any(v.get("compiler") == "gcc" for v in variants)
        and any(v.get("compiler") == "clang" for v in variants)
        and _equivalent_termux_compilers()
    )
    for settings in variants:
        if (
            aliases
            and settings.get("compiler") == "gcc"
            and any(
                other.get("compiler") == "clang"
                and all(
                    key in settings and key in other and settings[key] == other[key]
                    for key in settings.keys() | other.keys()
                    if key not in {"compiler", "directory"}
                )
                for other in variants
            )
        ):
            counts["equivalent"] += 1
            progress(
                f"Native variant: {settings.get('directory')} EQUIVALENT "
                "(equivalent Termux Clang driver)",
            )
            continue
        progress(f"Native variant: {settings.get('directory', 'build/forge-ci')}")
        counts["executed"] += 1
        started = time.monotonic()
        status = 0
        if action in {"test", "validate"} and not listing:
            report = build_directory(root, settings) / "forge-ci-tests.xml"
            if report.is_symlink():
                raise ValueError("Unsafe native test report path")
            report.unlink(missing_ok=True)
        if action in {"build", "types", "test", "validate", "static"}:
            status = build(root, settings, clean=True) if clean else build(root, settings)
        if not status and action in {"types", "validate", "static"}:
            status = (
                analyze(root, roots, settings, smart=True)
                if smart and not mandatory
                else analyze(root, roots, settings)
            )
        if not status and action in {"test", "validate"}:
            status = test_native(
                root,
                settings,
                changed=changed,
                filters=filters,
                listing=listing,
                mandatory=mandatory,
            )
        observe(
            "variant",
            directory=settings.get("directory", "build/forge-ci"),
            seconds=time.monotonic() - started,
            status=status,
        )
        if status == 130:
            counts["cancelled"] = True
            return 130
        progress(f"Native variant result: {'FAIL' if status else 'PASS'}")
        counts["failed"] += int(bool(status))
        failed = failed or bool(status)
    return int(failed)


def standalone(
    root: Path,
    roots: list[str],
    variants: list[dict[str, Any]],
    args: argparse.Namespace,
    filters: dict[str, str],
    hosted: bool,
) -> int:
    """Give standalone tests the validation dashboard without qualification credit."""
    from forge_ci.native_diagnostics import validate_native

    def execute() -> int:
        return run(
            root,
            roots,
            variants,
            "test",
            clean=args.clean or hosted,
            filters=filters,
            listing=args.list_tests,
            changed=args.changed_tests,
        )

    return validate_native(
        root,
        [("Native matrix", execute)],
        fail_fast=True,
        plain=args.plain or args.verbose or args.list_tests,
        profile="smart",
    )
