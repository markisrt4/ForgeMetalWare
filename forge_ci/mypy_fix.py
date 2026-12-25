"""Preview conservative return annotation corrections from mypy diagnostics."""

from __future__ import annotations

import argparse
import ast
import difflib
import io
import re
import tokenize
from pathlib import Path

from forge_ci.mypy_fixtures import preview_fixtures
from forge_ci.mypy_ignore import preview_unused_ignores

_DIAGNOSTIC = re.compile(
    r"^(.+?\.py):(\d+)(?::\d+)?: note: Use \"-> None\" if function does not return a value$"
)

_IGNORE_DIAGNOSTIC = re.compile(
    r"^(.+?\.py):(\d+)(?::\d+)?: error: Unused \"type: ignore\" comment  \[unused-ignore\]$"
)


_FIXTURE_DIAGNOSTIC = re.compile(
    r"^(.+?\.py):(\d+)(?::\d+)?: error: Function is missing a type annotation"
    r"(?: for one or more parameters)?  \[no-untyped-def\]$"
)


_TEST_RETURN_DIAGNOSTIC = re.compile(
    r"^(.+?\.py):(\d+)(?::\d+)?: error: Function is missing a return type annotation"
    r"  \[no-untyped-def\]$"
)


def test_return_lines(source: str, lines: set[int]) -> set[int]:
    """Select undecorated module-level tests for the existing AST return guard."""
    return {
        node.lineno
        for node in ast.parse(source, type_comments=True).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
        and node.lineno in lines
    }


def preview(source: str, lines: set[int]) -> tuple[str, int]:
    """Annotate eligible functions without reformatting their bodies."""
    tree = ast.parse(source, type_comments=True)
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    offsets = [0]
    for line in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    edits: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if (
            node.lineno not in lines
            or node.returns is not None
            or node.decorator_list
            or node.type_comment is not None
            or (node.name.startswith("__") and node.name != "__init__")
        ):
            continue
        if any(
            isinstance(item, (ast.Yield, ast.YieldFrom))
            or (
                isinstance(item, ast.Return)
                and item.value is not None
                and not (isinstance(item.value, ast.Constant) and item.value.value is None)
            )
            for item in ast.walk(node)
        ):
            continue
        if all(
            isinstance(item, ast.Pass)
            or isinstance(item, ast.Expr)
            and isinstance(item.value, ast.Constant)
            for item in node.body
        ):
            continue
        depth = 0
        for token in tokens:
            if token.start[0] < node.lineno:
                continue
            if token.type != tokenize.OP:
                continue
            if token.string in ("(", "[", "{"):
                depth += 1
            elif token.string in (")", "]", "}"):
                depth -= 1
            elif token.string == ":" and depth == 0:
                edits.append(offsets[token.start[0] - 1] + token.start[1])
                break
    result = source
    for offset in sorted(set(edits), reverse=True):
        result = result[:offset] + " -> None" + result[offset:]
    ast.parse(result, type_comments=True)
    return result, len(set(edits))


def main() -> int:
    """Preview or explicitly apply corrections from a fresh mypy log."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--allow-file", action="append", default=None)
    args = parser.parse_args()
    root = args.root.resolve()
    from forge_ci_engine.source_scope import configured_scope

    allowed = {root / name for name in configured_scope(root).files}
    if args.allow_file is not None:
        allowed.intersection_update(root / name for name in args.allow_file)
    targets: dict[Path, set[int]] = {}
    ignores: dict[Path, set[int]] = {}
    fixtures: dict[Path, set[int]] = {}
    test_returns: dict[Path, set[int]] = {}
    for line in args.log.read_text(encoding="utf-8").splitlines():
        match = _DIAGNOSTIC.match(line)
        destination = targets
        if match is None:
            match = _IGNORE_DIAGNOSTIC.match(line)
            destination = ignores
        if match is None:
            match = _FIXTURE_DIAGNOSTIC.match(line)
            destination = fixtures
        if match is None:
            match = _TEST_RETURN_DIAGNOSTIC.match(line)
            destination = test_returns
        if match is None:
            continue
        filename, number = match.groups()
        path = (root / filename).resolve()
        if (
            path.is_relative_to(root)
            and path.is_file()
            and not (root / filename).is_symlink()
            and path in allowed
            and root / filename == path
        ):
            destination.setdefault(path, set()).add(int(number))
    total = 0
    modified = 0
    ignored = 0
    fixture_count = 0
    for path in sorted(targets.keys() | ignores.keys() | fixtures.keys() | test_returns.keys()):
        with tokenize.open(path) as stream:
            source = stream.read()
        return_lines = targets.get(path, set())
        if path.name.startswith("test_") or path.name.endswith("_test.py"):
            return_lines = return_lines | test_return_lines(
                source, fixtures.get(path, set()) | test_returns.get(path, set())
            )
        updated, count = preview(source, return_lines)
        updated, removed = preview_unused_ignores(updated, ignores.get(path, set()))
        added = 0
        if path.name.startswith("test_") or path.name.endswith("_test.py"):
            updated, added = preview_fixtures(updated, fixtures.get(path, set()))
        ast.parse(updated, type_comments=True)
        if count or removed or added:
            name = path.relative_to(root).as_posix()
            print(
                "".join(
                    difflib.unified_diff(
                        source.splitlines(keepends=True),
                        updated.splitlines(keepends=True),
                        fromfile=f"a/{name}",
                        tofile=f"b/{name}",
                    )
                ),
                end="",
            )
            total += count
            ignored += removed
            fixture_count += added
            if args.apply:
                raw = path.read_bytes()
                encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
                if b"\r" in raw or raw.decode(encoding) != source:
                    raise ValueError(f"Unsupported source encoding or newline layout: {path}")
                path.write_bytes(updated.encode(encoding))
                modified += 1
    print(f"Proposed return annotations: {total}")
    print(f"Proposed unused-ignore removals: {ignored}")
    print(f"Proposed fixture annotations: {fixture_count}")
    print(f"Source modifications: {modified}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
