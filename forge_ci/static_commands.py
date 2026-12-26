"""Shared read-only documentation and module-size command construction."""

import sys
from pathlib import Path


def validator(module: str, *arguments: str, engine: Path | None = None) -> list[str]:
    """Build an isolated invocation for installed or source-tree validators."""
    if engine is None:
        return [sys.executable, "-I", "-m", module, *arguments]
    return [
        sys.executable,
        "-I",
        "-B",
        "-c",
        (
            "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
            "runpy.run_module(sys.argv.pop(1), run_name='__main__')"
        ),
        str(engine.resolve()),
        module,
        *arguments,
    ]


def markdown(root: Path, *, engine: Path | None = None) -> list[str]:
    """Validate repository Markdown links."""
    return validator("forge_ci_engine.check_markdown_links", "--root", str(root), engine=engine)


def mermaid(root: Path, legend: str, *, engine: Path | None = None) -> list[str]:
    """Validate diagram legends."""
    return validator(
        "forge_ci_engine.check_mermaid_legends",
        "--root",
        str(root),
        "--legend-class",
        legend,
        engine=engine,
    )
