"""Advisory Python structure, normalized duplicate fingerprints and coverage."""

import ast
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any


class Scope(ast.NodeVisitor):
    """Count independent paths in a single callable, excluding nested definitions."""

    def __init__(self) -> None:
        self.complexity = 1
        self.cognitive = 0
        self.depth = self.nesting = 0

    def generic_visit(self, node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return
        branch = isinstance(
            node,
            (
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.IfExp,
                ast.ExceptHandler,
                ast.comprehension,
                ast.match_case,
            ),
        )
        if isinstance(node, ast.BoolOp):
            self.complexity += len(node.values) - 1
        if isinstance(node, ast.comprehension):
            self.complexity += len(node.ifs)
        self.complexity += int(branch)
        self.depth += int(branch)
        self.cognitive += self.depth if branch else int(isinstance(node, ast.BoolOp))
        self.nesting = max(self.nesting, self.depth)
        super().generic_visit(node)
        self.depth -= int(branch)


def structure(content: bytes) -> dict[str, Any]:
    """Summarize function sizes and branch complexity without executing source."""
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError, RecursionError):
        return {"unparsed": True}
    sizes: list[dict[str, int]] = []
    classes: list[dict[str, int]] = []
    blocks = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            classes.append(
                {"line": node.lineno, "lines": (node.end_lineno or node.lineno) - node.lineno + 1}
            )
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            lines = (node.end_lineno or node.lineno) - node.lineno + 1
            scope = Scope()
            for statement in node.body:
                scope.visit(statement)
            sizes.append(
                {
                    "line": node.lineno,
                    "lines": lines,
                    "complexity": scope.complexity,
                    "nesting": scope.nesting,
                }
            )
            if lines >= 10:
                body = ast.Module(body=node.body, type_ignores=[])
                blocks.append([hashlib.sha256(ast.dump(body).encode()).hexdigest(), node.lineno])
    return {"functions": sizes, "classes": classes, "blocks": blocks}


def analyze(content: bytes, digest: str) -> dict[str, Any]:
    """Reuse only JSON diagnostics for this content and interpreter."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or tempfile.gettempdir()) / "forge-ci" / "metrics"
    key = f"python-v1-{sys.implementation.cache_tag}-{digest}"
    result = None
    try:
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        if cache.is_symlink() or cache.stat().st_uid != os.getuid() or cache.stat().st_mode & 0o077:
            return structure(content)
        with closing(sqlite3.connect(cache / "analysis.sqlite", timeout=0.1)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS files (key TEXT PRIMARY KEY, data TEXT)")
            row = db.execute("SELECT data FROM files WHERE key=?", (key,)).fetchone()
            if row:
                cached = json.loads(row[0])
                if isinstance(cached, dict) and isinstance(cached.get("blocks"), list):
                    return cached
            result = structure(content)
            db.execute("INSERT OR REPLACE INTO files VALUES (?,?)", (key, json.dumps(result)))
    except (OSError, sqlite3.Error, ValueError, TypeError):
        pass
    return result if result is not None else structure(content)


def coverage(root: Path) -> float | None:
    """Read existing coverage.py JSON as an unverified advisory observation."""
    path = root / "coverage.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * 1024**2:
            return None
        value = json.loads(path.read_bytes())["totals"]["percent_covered"]
        return float(value) if type(value) in (float, int) and 0 <= value <= 100 else None
    except (OSError, TypeError, ValueError, KeyError):
        return None


def ratio(categories: dict[str, Counter[str]]) -> float | None:
    production = categories.get("production", Counter())["source"]
    return categories.get("tests", Counter())["source"] / production if production else None
