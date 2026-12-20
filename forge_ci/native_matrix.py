"""Expand native quality configurations and execute their stages."""

from __future__ import annotations

from itertools import product
from pathlib import Path
from typing import Any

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


def run(
    root: Path,
    roots: list[str],
    variants: list[dict[str, Any]],
    action: str,
    *,
    smart: bool = False,
    clean: bool = False,
) -> int:
    """Run each variant sequentially and report its result."""
    failed = False
    for settings in variants:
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
            status = test_native(root, settings)
        print(f"Native variant result: {'FAIL' if status else 'PASS'}", flush=True)
        failed = failed or bool(status)
    return int(failed)
