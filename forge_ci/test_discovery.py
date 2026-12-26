"""Discover colocated Python test suites without importing project code."""

from pathlib import Path

from forge_ci_engine.source_scope import validation_files


def discover(root: Path, suite: str = "all") -> list[str]:
    """Return deterministic repository-relative unit and integration suites."""
    suites: set[str] = set()
    if suite not in {"unit", "integration", "all"}:
        raise ValueError("Unknown test suite")
    kinds = ("unit_test", "integration_test") if suite == "all" else (f"{suite}_test",)
    for path in validation_files(root, root, suffixes=(".py",)):
        relative = path.relative_to(root.resolve())
        if relative.parent.name in kinds and path.match("test_*.py"):
            suites.add(relative.parent.as_posix())
    return sorted(suites)
