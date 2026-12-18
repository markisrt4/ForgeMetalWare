"""Annotate standard pytest fixtures in diagnostic-selected test functions."""

import ast

_TYPES = {
    "tmp_path": "pathlib.Path",
    "tmp_path_factory": "pytest.TempPathFactory",
    "monkeypatch": "pytest.MonkeyPatch",
    "caplog": "pytest.LogCaptureFixture",
    "capsys": "pytest.CaptureFixture[str]",
    "capfd": "pytest.CaptureFixture[str]",
}


def preview_fixtures(source: str, lines: set[int]) -> tuple[str, int]:
    """Use qualified imports and skip files defining conflicting fixture names."""
    tree = ast.parse(source, type_comments=True)
    if any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in _TYPES
        for node in ast.walk(tree)
    ):
        return source, 0
    # Only reuse existing unaliased module imports or introduce fresh names.
    imports = {
        alias.name
        for node in tree.body
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.asname is None
    }
    bound = (
        {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        | {node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)}
        | {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
    )
    bound.update(
        alias.asname or alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
        if not (isinstance(node, ast.Import) and alias.name in imports and not alias.asname)
    )
    rows = source.splitlines(keepends=True)
    edits: list[tuple[int, int, str]] = []
    needed: set[str] = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if (
            node.lineno not in lines
            or not node.name.startswith("test_")
            or node.decorator_list
            or node.type_comment
        ):
            continue
        args = node.args
        positional = [*args.posonlyargs, *args.args]
        required = positional[: len(positional) - len(args.defaults)]
        required.extend(
            arg
            for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
            if default is None
        )
        for arg in required:
            annotation = _TYPES.get(arg.arg)
            if annotation is None or arg.annotation is not None or arg.type_comment:
                continue
            module = annotation.split(".")[0]
            if module in bound:
                continue
            if arg.end_lineno != arg.lineno or arg.end_col_offset is None:
                continue
            row = rows[arg.lineno - 1]
            column = len(row.encode()[: arg.end_col_offset].decode())
            edits.append((arg.lineno - 1, column, ": " + annotation))
            needed.add(module)
    if not edits:
        return source, 0
    for row_index, column, addition in sorted(edits, reverse=True):
        row = rows[row_index]
        rows[row_index] = row[:column] + addition + row[column:]
    missing = needed - imports
    if missing:
        # Insert before the first non-docstring/non-future statement.
        index = 0
        for node in tree.body:
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ) or (isinstance(node, ast.ImportFrom) and node.module == "__future__"):
                index = node.end_lineno or node.lineno
                continue
            break
        else:
            return source, 0
        if index == 0:
            first = tree.body[0]
            index = (
                min(
                    [
                        first.lineno,
                        *[d.lineno for d in getattr(first, "decorator_list", [])],
                    ]
                )
                - 1
            )
        rows[index:index] = [f"import {module}\n" for module in sorted(missing)]
    result = "".join(rows)
    ast.parse(result, type_comments=True)
    return result, len(edits)
