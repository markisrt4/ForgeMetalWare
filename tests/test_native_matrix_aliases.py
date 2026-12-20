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
