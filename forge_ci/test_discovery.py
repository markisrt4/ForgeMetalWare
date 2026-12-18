"""Discover colocated Python test suites without importing project code."""

from pathlib import Path

EXCLUDED = {".git", ".venv", "venv", "build", "dist", "__pycache__"}


def discover(root: Path, suite: str = "all") -> list[str]:
    """Return deterministic repository-relative unit and integration suites."""
    suites: set[str] = set()
    if suite not in {"unit", "integration", "all"}:
        raise ValueError("Unknown test suite")
    kinds = ("unit_test", "integration_test") if suite == "all" else (f"{suite}_test",)
    for kind in kinds:
        for path in root.rglob(f"{kind}/test_*.py"):
            relative = path.relative_to(root)
            if any(part in EXCLUDED or part.startswith(".venv-") for part in relative.parts):
                continue
            if path.is_file() and path.resolve().is_relative_to(root.resolve()):
                suites.add(relative.parent.as_posix())
    return sorted(suites)
