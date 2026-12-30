"""Regression coverage for Termux compiler alias handling."""

from pathlib import Path
from unittest.mock import patch

from forge_ci import native_matrix


def test_equivalent_alias_skips_only_matching_variant(tmp_path: Path) -> None:
    variants = [
        {"compiler": "gcc", "configuration": "Debug", "directory": "gcc-debug"},
        {"compiler": "clang", "configuration": "Debug", "directory": "clang-debug"},
        {"compiler": "gcc", "configuration": "Release", "directory": "gcc-release"},
    ]
    with (
        patch.object(native_matrix, "_equivalent_termux_compilers", return_value=True),
        patch.object(native_matrix, "build", return_value=0) as build,
    ):
        assert native_matrix.run(tmp_path, [], variants, "build") == 0
        assert [call.args[1] for call in build.call_args_list] == variants[1:]


def test_distinct_compilers_are_preserved(tmp_path: Path) -> None:
    variants = [{"compiler": "gcc"}, {"compiler": "clang"}]
    with (
        patch.object(native_matrix, "_equivalent_termux_compilers", return_value=False),
        patch.object(native_matrix, "build", return_value=0) as build,
    ):
        assert native_matrix.run(tmp_path, [], variants, "build") == 0
        assert build.call_count == 2


def test_non_termux_never_deduplicates() -> None:
    with patch.object(native_matrix, "is_termux", return_value=False):
        assert not native_matrix._equivalent_termux_compilers()


def test_driver_plan_normalizes_only_intermediate_object() -> None:
    first = (
        "Target: aarch64-unknown-linux-android24\n"
        ' "clang-21" "-cc1" "-o" "/tmp/--ec7891.o" "-x" "c++" "-"\n'
        ' "ld.lld" "/tmp/--ec7891.o" "-lc++_shared"\n'
    )
    second = first.replace("ec7891", "6f812c")
    normalize = native_matrix._normalize_driver_plan
    assert normalize(first) == normalize(second)
    assert normalize(first) != normalize(second.replace("-lc++_shared", "-lc++"))
    assert normalize(first) != normalize(second.replace("android24", "android28"))


def test_unrecognized_object_is_not_normalized() -> None:
    plan = ' "clang" "-o" "/tmp/custom.o"\n "ld" "/tmp/custom.o"\n'
    assert native_matrix._normalize_driver_plan(plan) == plan


def test_eight_digit_stdin_object() -> None:
    plan = '"-o" "/tmp/--abcdef12.o"\n"ld" "/tmp/--abcdef12.o"'
    assert "abcdef12" not in native_matrix._normalize_driver_plan(plan)
    assert native_matrix._normalize_driver_plan(plan + plan) == plan + plan


def test_execution_counts_separate_equivalent_variants(tmp_path: Path) -> None:
    from typing import Any

    from forge_ci.native_diagnostics import _observations

    rows: list[dict[str, Any]] = []
    token = _observations.set(rows)
    try:
        with (
            patch.object(native_matrix, "_equivalent_termux_compilers", return_value=True),
            patch.object(native_matrix, "build", return_value=1),
        ):
            variants = [{"compiler": "gcc"}, {"compiler": "clang"}]
            assert native_matrix.run(tmp_path, [], variants, "build") == 1
    finally:
        _observations.reset(token)
    assert rows[0] == {"stage": "matrix", "planned": 2, "executed": 1, "equivalent": 1, "failed": 1}
    assert rows[1]["seconds"] >= 0
