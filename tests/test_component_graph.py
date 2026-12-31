"""Enforce acyclic package dependencies, including lazy imports."""

import ast
from graphlib import TopologicalSorter
from pathlib import Path


def test_component_graph() -> None:
    root = Path(__file__).resolve().parents[1]
    layers = {
        "forge_core": set(),
        "forge_design": set(),
        "forge_ci_engine": {"forge_core"},
        "forge_release": {"forge_core", "forge_ci_engine"},
        "forge_ci": {"forge_core", "forge_ci_engine", "forge_release", "forge_design"},
        "forge_audit": {"forge_core", "forge_ci", "forge_release"},
    }
    tuple(TopologicalSorter(layers).static_order())
    for package, allowed in layers.items():
        for source in (root / package).rglob("*.py"):
            for node in ast.walk(ast.parse(source.read_bytes())):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                else:
                    continue
                for name in names:
                    target = name.partition(".")[0]
                    if target in layers and target != package:
                        assert target in allowed, (source, node.lineno, target)


def test_quality_policy_exports() -> None:
    """The existing adapter interfaces expose the same policy used by release."""
    from forge_ci import aggregate, native_build, policy
    from forge_core import quality_policy

    assert policy.effective_severity is quality_policy.effective_severity
    assert policy.module_policy is quality_policy.module_policy
    assert policy.warning_codes is quality_policy.warning_codes
    assert policy.TOOL_VERSIONS is quality_policy.TOOL_VERSIONS
    assert aggregate.MANDATORY_RUFF_RULES == quality_policy.MANDATORY_RUFF_RULES
    assert native_build.BUILD_INPUTS == quality_policy.BUILD_INPUTS
