"""Enforce documentation coverage for the non-private Python API."""

from __future__ import annotations

import argparse
import ast
import difflib
import io
import json
import re
import tokenize
from pathlib import Path

SOURCE_ROOT = Path("src/sdrforge")
DocumentedNode = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef


def _is_documented_name(name: str) -> bool:
    """Return whether a name is public or a public Python special method."""
    return not name.startswith("_") or name.startswith("__") and name.endswith("__")


def _base_name(node: ast.expr) -> str | None:
    """Return the terminal name of a class base expression."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_interface(node: ast.ClassDef) -> bool:
    """Return whether a class declares a protocol or abstract interface."""
    if any(_base_name(base) in {"Protocol", "ABC"} for base in node.bases):
        return True
    return any(
        isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(_base_name(decorator) == "abstractmethod" for decorator in member.decorator_list)
        for member in node.body
    )


def _public_symbols(path: Path, source: str | None = None) -> list[tuple[int, str, DocumentedNode]]:
    """Return public symbols plus private interface declarations in *path*."""
    tree = ast.parse(
        path.read_text(encoding="utf-8") if source is None else source,
        filename=str(path),
    )
    symbols: list[tuple[int, str, DocumentedNode]] = [(1, "module", tree)]

    def visit(body: list[ast.stmt], owner: str | None = None, *, interface: bool = False) -> None:
        """Collect public definitions without descending into local functions."""
        for node in body:
            if isinstance(node, ast.ClassDef):
                node_is_interface = _is_interface(node)
                if node.name.startswith("_") and not node_is_interface:
                    continue
                qualified_name = f"{owner}.{node.name}" if owner else node.name
                symbols.append((node.lineno, qualified_name, node))
                visit(node.body, qualified_name, interface=node_is_interface)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not interface and not _is_documented_name(node.name):
                    continue
                qualified_name = f"{owner}.{node.name}" if owner else node.name
                symbols.append((node.lineno, qualified_name, node))

    visit(tree.body)
    return symbols


def _parameters(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Return every declared parameter name for a function or method."""
    args = node.args
    names = [argument.arg for argument in (*args.posonlyargs, *args.args)]
    if args.vararg is not None:
        names.append(args.vararg.arg)
    names.extend(argument.arg for argument in args.kwonlyargs)
    if args.kwarg is not None:
        names.append(args.kwarg.arg)
    return names


def _returns_value(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return whether a function annotation declares a result."""
    annotation = node.returns
    return not (
        annotation is None
        or isinstance(annotation, ast.Constant)
        and annotation.value is None
        or isinstance(annotation, ast.Name)
        and annotation.id == "None"
    )


def documentation_errors(
    root: Path = SOURCE_ROOT,
    *,
    proposed: dict[Path, str] | None = None,
    paths: list[Path] | None = None,
) -> list[str]:
    """Return source locations for incomplete Doxygen documentation."""
    errors: list[str] = []
    from forge_ci_engine.source_scope import validation_files

    root = root.resolve()
    for path in sorted(validation_files(root, suffixes=(".py",)) if paths is None else paths):
        for line, name, node in _public_symbols(path, (proposed or {}).get(path)):
            docstring = ast.get_docstring(node, clean=False)
            location = f"{path}:{line}: {name}"
            if docstring is None:
                errors.append(f"{location}: missing docstring")
                continue
            if not docstring.lstrip().startswith("!"):
                errors.append(f'{location}: Doxygen docstring must start with """!')
            if "@brief" not in docstring:
                errors.append(f"{location}: missing @brief")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for parameter in _parameters(node):
                    pattern = rf"@param(?:\[[^]]+\])?\s+{re.escape(parameter)}\b"
                    if re.search(pattern, docstring) is None:
                        errors.append(f"{location}: missing @param {parameter}")
                if _returns_value(node) and "@return" not in docstring:
                    errors.append(f"{location}: missing @return")
                if not _returns_value(node) and "@return" in docstring:
                    errors.append(f"{location}: unexpected @return for a None return")
    return errors


def _without_docstrings(source: str) -> str:
    """Return an AST fingerprint excluding leading documentation strings."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and ast.get_docstring(node) is not None
        ):
            del node.body[0]
    return ast.dump(tree, include_attributes=False)


def _complete_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    content: str,
    vocabulary: dict[str, str],
) -> str:
    """Add descriptions supported by explicit vocabulary or existing prose."""
    for parameter in _parameters(node):
        pattern = rf"@param(?:\[[^]]+\])?\s+{re.escape(parameter)}\b"
        description = vocabulary.get(parameter)
        if parameter == "self":
            description = "Instance of this class."
        elif parameter == "cls":
            description = "Class receiving the call."
        if description and re.search(pattern, content) is None:
            addition = f"@param {parameter} {description}"
            names = _parameters(node)
            later = set(names[names.index(parameter) + 1 :])
            lines = content.split("\n")
            for index, line in enumerate(lines):
                match = re.match(r"@param(?:\[[^]]+\])?\s+(\w+)\b", line)
                if line.startswith("@return") or (match and match[1] in later):
                    lines.insert(index, addition)
                    break
            else:
                lines.append(addition)
            content = "\n".join(lines)
    if _returns_value(node) and "@return" not in content:
        if description := vocabulary.get("@return"):
            return content + f"\n@return {description}"
        match = re.search(
            r"@brief\s+(?:Returns?\s+|[^\n@]+?\band return\s+)([^\n@]+)",
            content,
        )
        if match:
            description = match.group(1).strip()
            if description:
                content += f"\n@return {description[0].upper()}{description[1:]}"
    return content


def documentation_fixes(
    path: Path, vocabulary: dict[str, str] | None = None, *, root: Path = SOURCE_ROOT
) -> str:
    """Return conservative structural corrections without writing the file."""
    source = path.read_bytes().decode("utf-8")
    original = source
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    def offset(line: int, column: int) -> int:
        prefix = lines[line - 1].encode("utf-8")[:column].decode("utf-8")
        return offsets[line - 1] + len(prefix)

    vocabulary = vocabulary or {}
    edits: list[tuple[int, int, str]] = []
    relative = path.resolve().relative_to(root.resolve()).as_posix()
    for _, name, node in _public_symbols(path, source):
        scope = f"{relative}::{name}::"
        scoped = {
            key[len(scope) :]: value for key, value in vocabulary.items() if key.startswith(scope)
        }
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        doc = ast.get_docstring(node)
        if doc is None and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name != "__init__" or not node.body:
                continue
            if not all(
                parameter == "self" or parameter in scoped for parameter in _parameters(node)
            ):
                continue
            statement = node.body[0]
            indent = " " * statement.col_offset
            if statement.lineno <= node.lineno or not lines[statement.lineno - 1].startswith(
                indent
            ):
                continue
            if lines[statement.lineno - 1][: statement.col_offset] != indent:
                continue
            content = _complete_function(node, "! @brief Initialize the instance.", scoped)
            newline = "\r\n" if "\r\n" in source else "\n"
            replacement = '"""' + content.replace("\n", newline + indent)
            replacement += newline + indent + '"""' + newline + indent
            start = offset(statement.lineno, statement.col_offset)
            edits.append((start, start, replacement))
            continue
        if not doc or not doc.strip("! \n\t"):
            continue
        statement = node.body[0]
        if not isinstance(statement, ast.Expr):
            continue
        start = offset(statement.lineno, statement.col_offset)
        end = offset(statement.end_lineno or statement.lineno, statement.end_col_offset or 0)
        literal = source[start:end]
        # Avoid rewriting escaped, concatenated or nonstandard literals.
        if not literal.startswith('"""') or not literal.endswith('"""'):
            continue
        if "\\" in literal or '"""' in literal[3:-3]:
            continue
        tokens = list(tokenize.generate_tokens(io.StringIO(literal).readline))
        if sum(token.type == tokenize.STRING for token in tokens) != 1:
            continue
        content = doc.lstrip()
        if not content.startswith("!"):
            content = "! " + content
        if "@brief" not in content:
            description = content[1:].lstrip()
            if description and not description.startswith(("@", "\\")):
                content = "! @brief " + description
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            content = _complete_function(node, content, scoped)
        if content == doc:
            continue
        indent = " " * statement.col_offset
        if lines[statement.lineno - 1][: statement.col_offset] != indent:
            continue
        newline = "\r\n" if "\r\n" in source else "\n"
        # Preserve existing physical lines when adding tags to a multiline literal.
        if "\n" in doc:
            raw = literal[3:-3]
            if not raw.startswith(doc.split("\n", 1)[0]):
                continue
            physical = raw.split(newline)
            old_lines = doc.split("\n")
            new_lines = content.split("\n")
            if len(physical) != len(old_lines) + 1:
                continue
            if physical[-1].strip():
                continue
            rebuilt = [new_lines[0]]
            cursor = 1
            for line in new_lines[1:]:
                if cursor < len(old_lines) and line == old_lines[cursor]:
                    rebuilt.append(physical[cursor])
                    cursor += 1
                elif line.startswith(("@param ", "@return ")):
                    rebuilt.append(indent + line)
                else:
                    break
            else:
                if cursor == len(old_lines):
                    rebuilt.append(physical[-1])
                    replacement = '"""' + newline.join(rebuilt)
                    replacement += '"""'
                    edits.append((start, end, replacement))
                continue
            continue
        else:
            replacement = '"""' + content.replace("\n", newline + indent)
            if "\n" in content:
                replacement += newline + indent
            replacement += '"""'
        edits.append((start, end, replacement))
    boundary = len(source)
    for start, end, replacement in sorted(edits, reverse=True):
        if not 0 <= start <= end <= boundary:
            raise ValueError(f"Overlapping or invalid documentation edits in {path}")
        source = source[:start] + replacement + source[end:]
        boundary = start
    if _without_docstrings(source) != _without_docstrings(original):
        raise ValueError(f"Executable code changed in {path}")
    return source


def apply_fixes(
    root: Path,
    *,
    preview: bool = False,
    vocabulary: dict[str, str] | None = None,
    proposed: dict[Path, str] | None = None,
    paths: list[Path] | None = None,
) -> int:
    """Preview or write verified docstring-only changes."""
    from forge_ci_engine.source_scope import validation_files

    root = root.resolve()
    changed = 0
    owned = set(validation_files(root, suffixes=(".py",)))
    selected = owned if paths is None else owned.intersection(path.absolute() for path in paths)
    for path in sorted(selected):
        original = path.read_bytes().decode("utf-8")
        corrected = documentation_fixes(path, vocabulary, root=root)
        if proposed is not None:
            proposed[path] = corrected
        if corrected == original:
            continue
        changed += 1
        if preview:
            print(
                "".join(
                    difflib.unified_diff(
                        original.splitlines(keepends=True),
                        corrected.splitlines(keepends=True),
                        fromfile=str(path),
                        tofile=str(path),
                    )
                ),
                end="",
            )
        else:
            if path.is_symlink() or path.resolve() != path.absolute():
                raise ValueError(f"Unsafe documentation correction path: {path}")
            if path.read_bytes() != original.encode("utf-8"):
                raise ValueError(f"Source changed during correction: {path}")
            path.write_bytes(corrected.encode("utf-8"))
    return changed


def load_vocabulary(path: Path) -> dict[str, str]:
    """Load explicit descriptions, rejecting ambiguous or malformed entries."""

    def unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate vocabulary key: {key}")
            result[key] = value
        return result

    data: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)
    if not isinstance(data, dict):
        raise TypeError("Vocabulary must be a JSON object")
    result: dict[str, str] = {}
    for key, value in data.items():
        parts = key.split("::")
        if len(parts) != 3:
            raise ValueError(f"Invalid vocabulary key: {key}")
        filename, symbol, parameter = parts
        if (
            not filename.endswith(".py")
            or any(part in {"", ".", ".."} for part in filename.split("/"))
            or "\\" in filename
            or not all(part.isidentifier() for part in symbol.split("."))
            or not (parameter.isidentifier() or parameter == "@return")
            or not isinstance(value, str)
            or not value.strip()
            or any(char in value for char in ("\n", "\r", "\\", '"', "@"))
        ):
            raise ValueError(f"Invalid vocabulary entry: {key}")
        result[key] = value
    return result


def main() -> int:
    """Print missing documentation and return a CI-friendly status code."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fix", action="store_true", help="Apply safe structural fixes")
    mode.add_argument("--diff", action="store_true", help="Preview safe structural fixes")
    parser.add_argument("--root", type=Path, default=SOURCE_ROOT)
    parser.add_argument("--scope-root", type=Path)
    parser.add_argument("--vocabulary", type=Path, help="JSON parameter descriptions")
    parser.add_argument("--severity", nargs=2, choices=("warning", "error"))
    args = parser.parse_args()
    vocabulary: dict[str, str] = {}
    if args.vocabulary:
        try:
            vocabulary = load_vocabulary(args.vocabulary)
        except (TypeError, ValueError, OSError) as exc:
            parser.error(str(exc))
    from forge_ci_engine.source_scope import validation_files

    args.root = args.root.resolve()
    try:
        paths = validation_files(args.root, args.scope_root, suffixes=(".py",))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    proposed: dict[Path, str] = {}
    if args.fix or args.diff:
        changed = apply_fixes(
            args.root, preview=args.diff, vocabulary=vocabulary, proposed=proposed, paths=paths
        )
        print(f"{changed} file(s) with safe documentation corrections.")
    errors = documentation_errors(
        args.root, proposed=proposed if args.diff else None, paths=paths
    )
    if not errors:
        print("All non-private Python symbols have complete Doxygen documentation.")
        return 0

    print("Doxygen documentation errors:")
    for error in errors:
        print(f"  {error}")
    print(f"\n{len(errors)} documentation error(s) found.")
    if args.severity:
        from forge_core.documentation import documentation_status

        return documentation_status(errors, args.severity)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
