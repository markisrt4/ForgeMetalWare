"""Require a configured diagram legend in Markdown documents that use Mermaid."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path

EXCLUDED_PARTS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "build",
    "dist",
}

MERMAID_FENCE = "```mermaid"


def iter_markdown(root: Path, *, paths: list[Path] | None = None) -> Iterator[Path]:
    from forge_ci_engine.source_scope import validation_files

    root = root.resolve()
    for path in validation_files(root, suffixes=(".md",)) if paths is None else paths:
        if any(
            part in EXCLUDED_PARTS or part.startswith(".venv-")
            for part in path.relative_to(root).parts
        ):
            continue
        yield path


class LegendParser(HTMLParser):
    def __init__(self, legend_class: str) -> None:
        super().__init__()
        self.legend_class = legend_class
        self.found = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if any(
            name == "class" and self.legend_class in (value or "").split() for name, value in attrs
        ):
            self.found = True


def has_legend(text: str, legend_class: str) -> bool:
    parser = LegendParser(legend_class)
    parser.feed(text)
    parser.close()
    return parser.found


def missing_legends(
    root: Path, legend_class: str, *, paths: list[Path] | None = None
) -> list[Path]:
    """Find Markdown files containing Mermaid diagrams without the configured legend."""
    root = root.resolve()
    missing = []
    for path in iter_markdown(root, paths=paths):
        text = path.read_text(encoding="utf-8")
        if MERMAID_FENCE in text and not has_legend(text, legend_class):
            missing.append(path.relative_to(root))
    return missing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--legend-class", required=True)
    parser.add_argument("--scope-root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    from forge_ci_engine.source_scope import validation_files

    try:
        paths = validation_files(root, args.scope_root, suffixes=(".md",))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    missing = missing_legends(root, args.legend_class, paths=paths)

    if missing:
        print(
            "Mermaid documents missing the configured diagram legend:",
            file=sys.stderr,
        )
        for path in missing:
            print(f"  {path}", file=sys.stderr)
        return 1

    print("Mermaid legend check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
