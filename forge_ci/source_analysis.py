"""Measure working tree sources without importing or executing them."""

import ast
import hashlib
import importlib
import io
import tokenize
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict
from functools import cache
from pathlib import Path
from typing import Any

from forge_ci.cpp_naming import CPP_SUFFIXES, HEADER_SUFFIXES, declarations
from forge_ci.metrics_analysis import Scope

Row = dict[str, Any]
SUFFIXES = CPP_SUFFIXES | HEADER_SUFFIXES | {".py", ".c"}
BRANCHES = {
    "if_statement",
    "while_statement",
    "for_statement",
    "for_range_loop",
    "do_statement",
    "case_statement",
    "catch_clause",
    "conditional_expression",
}


def python_functions(content: bytes, comments: set[int], row: Row) -> Iterator[Row]:
    """Measure Python callables independently, retaining normalized body hashes."""
    tree = ast.parse(content)
    row["dependencies"] = sorted(
        {
            alias.name
            for item in ast.walk(tree)
            if isinstance(item, ast.Import)
            for alias in item.names
        }
        | {
            item.module
            for item in ast.walk(tree)
            if isinstance(item, ast.ImportFrom) and item.module
        }
    )
    for token in tokenize.tokenize(io.BytesIO(content).readline):
        if token.type == tokenize.COMMENT and not token.line[: token.start[1]].strip():
            comments.add(token.start[0])
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        scope = Scope()
        for statement in node.body:
            scope.visit(statement)
        args = node.args
        yield dict(
            name=node.name,
            line=node.lineno,
            lines=(node.end_lineno or node.lineno) - node.lineno + 1,
            parameters=len(args.args + args.posonlyargs + args.kwonlyargs)
            + int(bool(args.vararg))
            + int(bool(args.kwarg)),
            complexity=scope.complexity,
            cognitive=scope.cognitive,
            nesting=scope.nesting,
            digest=hashlib.sha256(
                ast.dump(ast.Module(body=node.body, type_ignores=[])).encode()
            ).hexdigest(),
            delegation=len(node.body) == 1
            and isinstance(node.body[0], (ast.Return, ast.Expr))
            and isinstance(node.body[0].value, ast.Call),
        )


@cache
def parser(language: str) -> Any:
    """Load the optional grammar only when native sources occur."""
    ts = importlib.import_module("tree_sitter")
    return ts.Parser(ts.Language(importlib.import_module("tree_sitter_" + language).language()))


def walk(node: Any, depth: int = 0) -> Iterator[tuple[Any, int]]:
    """Traverse a syntax tree with control-flow depth."""
    yield node, depth
    for child in node.children:
        yield from walk(child, depth + int(node.type in BRANCHES))


def native_functions(content: bytes, language: str, comments: set[int], row: Row) -> Iterator[Row]:
    """Count executable decisions and comment-only lines from parsed tokens."""
    root = parser(language).parse(content).root_node
    if root.has_error:
        row["incomplete"] = "syntax errors or unresolved macros"
    code: set[int] = set()
    for node, _ in walk(root):
        if not node.children:
            (comments if node.type == "comment" else code).update(
                range(node.start_point.row + 1, node.end_point.row + 2)
            )
        if node.type == "preproc_include":
            header = node.child_by_field_name("path")
            if header:
                row.setdefault("dependencies", []).append(header.text.decode(errors="replace"))
        if node.type == "function_declarator" and node.parent.type in {
            "declaration",
            "field_declaration",
        }:
            symbol = node.child_by_field_name("declarator")
            if symbol:
                row.setdefault("api", []).append(
                    dict(name=symbol.text.decode(errors="replace"), line=node.start_point.row + 1)
                )
        if node.type != "function_definition":
            continue
        decl = node.child_by_field_name("declarator")
        body = node.child_by_field_name("body")
        if decl is None or body is None:
            continue
        function = next((n for n, _ in walk(decl) if n.type == "function_declarator"), None)
        if not function:
            continue
        name = function.child_by_field_name("declarator")
        params = function.child_by_field_name("parameters")
        if not name or not params:
            continue
        decisions = []
        digest = hashlib.sha256()
        calls = 0
        for part, depth in walk(body):
            if part.type in BRANCHES or part.type in {"&&", "||"}:
                decisions.append(1 + depth)
            if not part.children and part.type != "comment":
                digest.update(part.text + b"\0")
            calls += int(part.type == "call_expression")
        yield dict(
            name=name.text.decode(errors="replace"),
            line=node.start_point.row + 1,
            lines=node.end_point.row - node.start_point.row + 1,
            parameters=0
            if params.text == b"(void)"
            else sum("parameter_declaration" in child.type for child in params.children),
            complexity=1 + len(decisions),
            cognitive=sum(decisions),
            nesting=max((d + 1 for n, d in walk(body) if n.type in BRANCHES), default=0),
            digest=digest.hexdigest(),
            delegation=calls == 1 and body.named_child_count == 1 and not decisions,
        )
    comments.difference_update(code)
    comments.difference_update(
        i for i, line in enumerate(content.splitlines(), 1) if not line.strip()
    )


def measure(path: Path, content: bytes, cpp: bool) -> Row:
    """Return a file record including explicitly incomplete measurements."""
    language = (
        "python"
        if path.suffix == ".py"
        else "c"
        if path.suffix == ".c" or (path.suffix == ".h" and not cpp)
        else "cpp"
    )
    category = (
        "generated"
        if "generated" in path.parts
        else "third_party"
        if set(path.parts) & {"vendor", "vendored", "third_party", "third-party", "external"}
        else "project"
    )
    lines = content.splitlines()
    blank = sum(not line.strip() for line in lines)
    row: Row = dict(
        language=language,
        category=category,
        component=component(path),
        bytes=len(content),
        lines=len(lines),
        blank=blank,
        functions=[],
    )
    comments: set[int] = set()
    if language == "cpp":
        row["types"] = [asdict(item) for item in declarations(content.decode(errors="replace"))]
    try:
        row["functions"] = list(
            python_functions(content, comments, row)
            if language == "python"
            else native_functions(content, language, comments, row)
        )
    except ImportError:
        row["incomplete"] = "install forge-ci[analysis]"
        return row
    except (SyntaxError, ValueError, RecursionError, tokenize.TokenError):
        row["incomplete"] = "parse failed"
        return row
    row.update(comments=len(comments), sloc=len(lines) - blank - len(comments))
    return row


def component(path: Path) -> str:
    """Group matching source and include subtrees."""
    parts = path.parts[:-1]
    if parts and parts[0] in {"src", "include", "lib"}:
        parts = parts[1:]
    return parts[0] if parts else "."


def totals(rows: list[Row]) -> Row:
    """Aggregate physical counts and callable maxima."""
    counts: Counter[str] = Counter()
    functions = []
    for row in rows:
        counts.update(
            {key: row[key] for key in ("bytes", "lines", "blank", "sloc", "comments") if key in row}
        )
        functions.extend(row["functions"])
    return dict(
        counts,
        files=len(rows),
        functions=len(functions),
        maxima={
            key: max((f[key] for f in functions), default=0)
            for key in ("lines", "complexity", "cognitive", "nesting", "parameters")
        },
    )
