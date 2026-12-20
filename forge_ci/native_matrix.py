"""Expand native quality configurations and execute their stages."""

from __future__ import annotations

import os
import re
import subprocess
from itertools import product
from pathlib import Path
from typing import Any

from forge_ci.environment import is_termux, platform_tool
from forge_ci.native_build import build, build_directory
from forge_ci.native_quality import analyze, test_native


def expand(root: Path, settings: dict[str, Any], matrix: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate and expand compiler, configuration and sanitizer axes."""
    if matrix.keys() - {"compilers", "configurations", "sanitizers"}:
        raise ValueError("Unknown native matrix axis")
    base = build_directory(root, settings)
    axes: list[list[str]] = []
    for key, default in (
        ("compilers", settings.get("compiler", "default")),
        ("configurations", settings.get("configuration", "Debug")),
        ("sanitizers", settings.get("sanitizer", "none")),
    ):
        values = matrix.get(key, [default])
        if (
            not isinstance(values, list)
            or not values
            or any(not isinstance(value, str) for value in values)
        ):
            raise ValueError(f"Invalid native matrix axis: {key}")
        if len(set(values)) != len(values):
            raise ValueError(f"Duplicate native matrix axis: {key}")
        axes.append(values)
    variants: list[dict[str, Any]] = []
    for compiler, configuration, sanitizer in product(*axes):
        variant = dict(
            settings,
            compiler=compiler,
            configuration=configuration,
            sanitizer=sanitizer,
        )
        build_directory(root, variant)
        name = f"{compiler}-{configuration}-{sanitizer.replace(',', '+')}"
        variant["directory"] = str((base / name).relative_to(root))
        build_directory(root, variant)
        variants.append(variant)
    return variants


def _normalize_driver_plan(plan: str) -> str:
    """Normalize only the random stdin intermediate object used by Clang."""
    matches = re.findall(r'"-o" "([^"\n]*/--[0-9a-f]{6}\.o)"', plan)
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
) -> int:
    """Run each variant sequentially and report its result."""
    failed = False
    aliases = (
        any(v.get("compiler") == "gcc" for v in variants)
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
                    settings.get(key) == other.get(key)
                    for key in settings.keys() | other.keys()
                    if key not in {"compiler", "directory"}
                )
                for other in variants
            )
        ):
            print(
                f"Native variant: {settings.get('directory')} SKIP "
                "(equivalent Termux Clang driver)",
                flush=True,
            )
            continue
        print(f"Native variant: {settings.get('directory', 'build/forge-ci')}", flush=True)
        status = 0
        if action in {"build", "types", "test", "validate", "static"}:
            status = build(root, settings, clean=True) if clean else build(root, settings)
        if not status and action in {"types", "validate", "static"}:
            status = (
                analyze(root, roots, settings, smart=True)
                if smart
                else analyze(root, roots, settings)
            )
        if not status and action in {"test", "validate"}:
            status = (
                test_native(root, settings, changed=True)
                if changed and action == "test"
                else test_native(root, settings)
            )
        print(f"Native variant result: {'FAIL' if status else 'PASS'}", flush=True)
        failed = failed or bool(status)
    return int(failed)
