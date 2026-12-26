# SPDX-FileCopyrightText: 2026 Mark G. Russell
# SPDX-License-Identifier: MIT

"""Validate repository-local Markdown link destinations and section anchors."""

from __future__ import annotations

import argparse
import html
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

PROJECT_ROOT = Path.cwd()
EXCLUDED_PARTS = {
    ".git",
    ".github",
    ".venv",
    "venv",
    "__pycache__",
    "build",
    "dist",
}

INLINE_LINK_PATTERN = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
REFERENCE_LINK_PATTERN = re.compile(r"(?m)^\s*\[[^\]]+\]:\s*(\S+)")
HEADING_PATTERN = re.compile(r"(?m)^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
HTML_ID_PATTERN = re.compile(
    r"\b(?:id|name)\s*=\s*[\"']([^\"']+)[\"']",
    re.IGNORECASE,
)
HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
MARKDOWN_LINK_TEXT_PATTERN = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
MARKDOWN_PUNCTUATION_PATTERN = re.compile(r"[`*_~]")
SLUG_PUNCTUATION_PATTERN = re.compile(r"[^\w\-\s]", re.UNICODE)
WHITESPACE_PATTERN = re.compile(r"\s+")


def _markdown_files(root: Path | None = None, *, paths: list[Path] | None = None) -> list[Path]:
    """Return Markdown files that belong to the source tree."""
    from forge_ci_engine.source_scope import validation_files

    root = PROJECT_ROOT if root is None else root.resolve()
    files: list[Path] = []
    for path in validation_files(root, suffixes=(".md",)) if paths is None else paths:
        relative = path.relative_to(root)
        if any(part in EXCLUDED_PARTS or part.startswith(".venv-") for part in relative.parts):
            continue
        if path.resolve().is_relative_to(root.resolve()):
            files.append(path)
    return sorted(files)


def _strip_optional_title(destination: str) -> str:
    """Remove an optional Markdown link title from a destination."""
    destination = destination.strip()
    if destination.startswith("<") and ">" in destination:
        return destination[1 : destination.index(">")]

    match = re.match(r"^(\S+)(?:\s+[\"'].*[\"'])?$", destination)
    return match.group(1) if match else destination


def _local_destination(
    destination: str,
    source_path: Path,
    root: Path | None = None,
) -> tuple[Path, str] | None:
    """Resolve a repository-local path and decoded fragment, if applicable."""
    destination = _strip_optional_title(destination)
    if not destination:
        return None

    parsed = urlsplit(destination)
    if parsed.scheme or parsed.netloc:
        return None
    if destination.startswith(("mailto:", "tel:")):
        return None

    decoded_path = unquote(parsed.path)
    fragment = unquote(parsed.fragment)

    if not decoded_path:
        if fragment:
            return source_path.resolve(strict=False), fragment
        return None

    if decoded_path.startswith("/"):
        target = (PROJECT_ROOT if root is None else root) / decoded_path.lstrip("/")
    else:
        target = source_path.parent / decoded_path

    try:
        resolved = target.resolve(strict=False)
    except OSError:
        resolved = target.absolute()
    return resolved, fragment


def _destinations(markdown: str) -> list[str]:
    """Extract inline, image, and reference-style Markdown destinations."""
    destinations = [match.group(1) for match in INLINE_LINK_PATTERN.finditer(markdown)]
    destinations.extend(match.group(1) for match in REFERENCE_LINK_PATTERN.finditer(markdown))
    return destinations


def _heading_slug(heading: str) -> str:
    """Return a GitHub-style anchor slug for one Markdown heading."""
    value = HTML_TAG_PATTERN.sub("", heading)
    value = MARKDOWN_LINK_TEXT_PATTERN.sub(r"\1", value)
    value = MARKDOWN_PUNCTUATION_PATTERN.sub("", value)
    value = html.unescape(value).strip().lower()
    value = SLUG_PUNCTUATION_PATTERN.sub("", value)
    return WHITESPACE_PATTERN.sub("-", value)


def _markdown_anchors(path: Path) -> set[str]:
    """Return generated heading anchors and explicit HTML ids for a Markdown file."""
    markdown = path.read_text(encoding="utf-8")
    anchors = set(HTML_ID_PATTERN.findall(markdown))
    slug_counts: dict[str, int] = {}

    for match in HEADING_PATTERN.finditer(markdown):
        base_slug = _heading_slug(match.group(1))
        if not base_slug:
            continue
        count = slug_counts.get(base_slug, 0)
        slug_counts[base_slug] = count + 1
        slug = base_slug if count == 0 else f"{base_slug}-{count}"
        anchors.add(slug)

    return anchors


def inspect_links(
    root: Path, *, paths: list[Path] | None = None
) -> tuple[list[str], int, int, int]:
    """Inspect local links using the same rules as the command-line gate."""
    root = root.resolve()
    failures: list[str] = []
    checked_files = 0
    checked_links = 0
    checked_anchors = 0
    from forge_ci_engine.source_scope import validation_files

    owned_markdown = set(validation_files(root, suffixes=(".md",)))
    anchor_cache: dict[Path, set[str]] = {}

    for path in _markdown_files(root, paths=paths):
        checked_files += 1
        markdown = path.read_text(encoding="utf-8")
        for destination in _destinations(markdown):
            local = _local_destination(destination, path, root)
            if local is None:
                continue

            target, fragment = local
            checked_links += 1
            try:
                target.relative_to(root)
            except ValueError:
                failures.append(f"{path.relative_to(root)}: link escapes repository: {destination}")
                continue

            if not target.exists():
                failures.append(f"{path.relative_to(root)}: missing link target: {destination}")
                continue

            if not fragment or target not in owned_markdown:
                continue

            checked_anchors += 1
            anchors = anchor_cache.setdefault(target, _markdown_anchors(target))
            if fragment not in anchors:
                failures.append(
                    f"{path.relative_to(root)}: missing Markdown anchor "
                    f"#{fragment} in {target.relative_to(root)}"
                )

    return failures, checked_files, checked_links, checked_anchors


def main() -> int:
    """Fail when a repository-local Markdown link or anchor is invalid."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--scope-root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    from forge_ci_engine.source_scope import validation_files

    try:
        paths = validation_files(root, args.scope_root, suffixes=(".md",))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    failures, checked_files, checked_links, checked_anchors = inspect_links(root, paths=paths)

    if failures:
        print("\n".join(failures), file=sys.stderr)
        print(
            f"{len(failures)} broken repository-local Markdown link(s)",
            file=sys.stderr,
        )
        return 1

    print(
        f"Validated {checked_links} repository-local Markdown links "
        f"({checked_anchors} section anchors) across {checked_files} files."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
