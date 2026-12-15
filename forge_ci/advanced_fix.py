"""Plan explicitly reviewed advanced Ruff edits without blanket unsafe fixes."""

import ast
from dataclasses import dataclass


@dataclass(frozen=True)
class Edit:
    """A source replacement using character offsets."""

    start: int
    end: int
    replacement: str


def exception_edit(source: str, row: int, column: int) -> Edit | None:
    """Identify a TRY004 candidate without changing exception contracts."""
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or node.lineno != row:
            continue
        if not isinstance(node.exc, ast.Call):
            continue
        name = node.exc.func
        if not isinstance(name, ast.Name) or name.id != "ValueError":
            continue
        line = lines[name.lineno - 1]
        start_column = len(line.encode("utf-8")[: name.col_offset].decode("utf-8"))
        if column not in (node.col_offset + 1, start_column + 1):
            continue
        start = sum(map(len, lines[: name.lineno - 1])) + start_column
        return Edit(start, start + len(name.id), "TypeError")
    return None


def apply_edits(source: str, edits: list[Edit]) -> str:
    """Apply nonoverlapping edits and reject syntactically invalid results."""
    previous = len(source)
    for edit in sorted(edits, key=lambda item: item.start, reverse=True):
        if not 0 <= edit.start <= edit.end <= previous:
            raise ValueError("Overlapping or invalid correction")
        source = source[: edit.start] + edit.replacement + source[edit.end :]
        previous = edit.start
    ast.parse(source)
    return source


def return_none_edit(source: str, row: int) -> Edit | None:
    """Remove an explicit None return while preserving the return statement."""
    lines = source.splitlines(keepends=True)
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Return) or node.lineno != row:
            continue
        value = node.value
        if not isinstance(value, ast.Constant) or value.value is not None:
            continue
        if node.end_lineno != row or node.end_col_offset is None:
            continue
        line = lines[row - 1]
        start = len(line.encode("utf-8")[: node.col_offset].decode("utf-8"))
        end = len(line.encode("utf-8")[: node.end_col_offset].decode("utf-8"))
        if line[start:end].strip() != "return None":
            continue
        offset = sum(map(len, lines[: row - 1]))
        return Edit(offset + start, offset + end, "return")
    return None


def try_return_edit(source: str, row: int) -> Edit | None:
    """Move a terminal literal return into else."""
    lines = source.splitlines(keepends=True)
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Try) or node.orelse or node.finalbody:
            continue
        if not node.handlers or len(node.body) < 2:
            continue
        tail = node.body[-1]
        if not isinstance(tail, ast.Return) or tail.lineno != row:
            continue
        if tail.end_lineno != row or node.end_lineno is None:
            continue
        # Only constants cannot introduce an exception outside the handler.
        if tail.value is not None and not isinstance(tail.value, ast.Constant):
            continue
        line = lines[row - 1]
        indent = line[: len(line) - len(line.lstrip())]
        parent = lines[node.lineno - 1][: node.col_offset]
        if not indent.startswith(parent) or indent == parent:
            continue
        if not line.lstrip().startswith("return"):
            continue
        last = lines[node.end_lineno - 1]
        newline = "\r\n" if line.endswith("\r\n") else "\n"
        if not line.endswith("\n") or not last.endswith("\n"):
            continue
        start = sum(map(len, lines[: row - 1]))
        end = sum(map(len, lines[: node.end_lineno]))
        middle = "".join(lines[row : node.end_lineno])
        return Edit(start, end, middle + parent + "else:" + newline + line)
    return None
