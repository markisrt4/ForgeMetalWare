"""Plan deterministic, comment-only Doxygen edits from Clang source ranges."""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from forge_ci.cpp_naming import TOKEN
from forge_ci.environment import platform_tool
from forge_ci.native_adapter import sources
from forge_ci.optimize_compile_db import compilation_context
from forge_core.process_control import run_owned

Node = dict[str, Any]
REQUIRED = "FORGE_DOC_REQUIRED"
FUNCTIONS = {
    "FunctionDecl",
    "CXXMethodDecl",
    "CXXConstructorDecl",
    "CXXDestructorDecl",
    "CXXConversionDecl",
}
TEMPLATES = {
    "ClassTemplateDecl",
    "FunctionTemplateDecl",
    "TypeAliasTemplateDecl",
    "VarTemplateDecl",
}
PARAMETERS = {"TemplateTypeParmDecl", "NonTypeTemplateParmDecl", "TemplateTemplateParmDecl"}
RECORDS = {"CXXRecordDecl", "EnumDecl"}
MEMBERS = {"FieldDecl", "VarDecl", "EnumConstantDecl", "TypeAliasDecl", "TypedefDecl"}


def declarations(node: Node, scope: str = "") -> Iterator[tuple[Node, Node, str]]:
    """Visit spelled declarations only, excluding included files and function bodies."""
    for wrapper in node.get("inner", []):
        kind = wrapper["kind"]
        loc = wrapper.get("loc", {})
        if wrapper.get("isImplicit") or "includedFrom" in loc or "expansionLoc" in loc:
            continue
        if kind in {"NamespaceDecl", "LinkageSpecDecl", "ExportDecl"}:
            prefix = wrapper.get("name", "")
            yield from declarations(wrapper, scope + (prefix + "::" if prefix else ""))
            continue
        declaration: Node = wrapper
        if kind in TEMPLATES:
            declaration = next(
                (
                    child
                    for child in wrapper["inner"]
                    if child["kind"] in FUNCTIONS | RECORDS | MEMBERS
                ),
                {},
            )
            kind = str(declaration.get("kind", ""))
        if kind not in FUNCTIONS | RECORDS | MEMBERS:
            continue
        if kind == "CXXRecordDecl" and not declaration.get("completeDefinition"):
            continue
        name = declaration.get("name", "")
        if name and "offset" in loc and "offset" in wrapper["range"]["begin"]:
            yield wrapper, declaration, scope + name
        if kind in RECORDS:
            yield from declarations(declaration, scope + (name + "::" if name else ""))


def words(identifier: str) -> str:
    """Split snake case and camel case without guessing behavior."""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", identifier)
    return " ".join(text.replace("_", " ").split()).lower() or "Value"


def type_label(value: str) -> str:
    """Avoid inserting expressions or comment delimiters from type spellings."""
    if not re.fullmatch(r"[\w :*&<>,]+", value):
        return ""
    return f" ({value})"


def fields(wrapper: Node, node: Node, comment: str) -> list[str]:
    """Preserve implicit summaries and existing Doxygen tag variants."""
    if re.search(r"[@\\](?:copydoc|inheritdoc|copybrief)\b", comment):
        return []
    lines = []
    body = re.sub(r"(?m)^\s*(?:/\*+!?|///+|//!|\*)\s*", "", comment).strip()
    if not re.search(r"[@\\](?:brief|short)\b", comment) and (
        not body or body.startswith(("@", "\\", "/"))
    ):
        label = words(node["name"])
        if node["kind"] in MEMBERS:
            label += type_label(node.get("type", {}).get("qualType", ""))
        lines.append(f"@brief {label[0].upper() + label[1:]}. {REQUIRED}")
    for tag, parent, kinds in (("tparam", wrapper, PARAMETERS), ("param", node, {"ParmVarDecl"})):
        documented = set(
            re.findall(rf"[@\\]{tag}\b\s*(?:\[[^\]]+\]\s*)?([\w]+(?:\s*,\s*\w+)*)", comment)
        )
        names = {part.strip() for group in documented for part in group.split(",")}
        for child in parent.get("inner", []):
            name = child.get("name")
            if child["kind"] not in kinds or not name or name in names:
                continue
            hint = type_label(child.get("type", {}).get("qualType", ""))
            lines.append(f"@{tag} {name} {words(name)}{hint}. {REQUIRED}")
    if node["kind"] in FUNCTIONS - {"CXXConstructorDecl", "CXXDestructorDecl"}:
        signature = node["type"]["qualType"]
        result = signature.rsplit(" -> ", 1)[-1].split("(", 1)[0].strip()
        if result != "void" and not re.search(r"[@\\](?:returns?|retval|result)\b", comment):
            lines.append(f"@return Result{type_label(result)}. {REQUIRED}")
    return lines


def plan(data: bytes, tree: Node, path: Path) -> bytes:
    """Use byte offsets, preserving CRLF, UTF-8, indentation and original comments."""
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    comments = [
        m.span()
        for m in TOKEN.finditer(data.decode("latin1"))
        if m.group().startswith(("/**", "/*!", "///", "//!"))
    ]
    edits: dict[int, bytes] = {}
    for wrapper, node, symbol in declarations(tree):
        start = wrapper["range"]["begin"]["offset"]
        position = node["loc"].get("offset")
        if position is None or not 0 <= start <= position < len(data):
            continue
        leading = data[data.rfind(b"\n", 0, start) + 1 : start]
        indent = re.match(rb"[ \t]*", leading)
        assert indent is not None
        spaces = indent.group()
        attached = next(
            (
                n
                for n in node.get("inner", []) + wrapper.get("inner", [])
                if n["kind"] == "FullComment"
            ),
            None,
        )
        comment = b""
        right = start
        if attached:
            offset = attached["loc"].get("offset")
            end = attached["range"]["end"].get("offset")
            if offset is None or end is None or offset >= start:
                continue
            spans = [(a, b) for a, b in comments if a <= end and b > offset]
            if not spans or data[spans[-1][1] : start].strip():
                continue
            left, right = spans[0][0], spans[-1][1]
            comment = data[left:right]
        if re.search(rb"[@\\](?:file|mainpage|defgroup|page)\b", comment):
            comment = b""
        missing = fields(wrapper, node, comment.decode("utf-8"))
        if not missing:
            continue
        if start in edits:
            raise ValueError(
                f"{path}: shared declaration range near {symbol}. Split declarations first"
            )
        if data[:start].rstrip().endswith(b"\\"):
            raise ValueError(f"{path}: unsafe line continuation near {symbol}")
        encoded = [line.encode() for line in missing]
        if comment.startswith(b"/*"):
            close = right - 2
            line = data.rfind(b"\n", 0, close) + 1
            prefix = spaces + b" * "
            if not data[line:close].strip():
                at = line
                insertion = b"".join(prefix + tag + newline for tag in encoded)
            else:
                at = close
                insertion = (
                    newline + b"".join(prefix + tag + newline for tag in encoded) + spaces + b" "
                )
        elif comment:
            at = start
            prefix = b"//! " if comment.startswith(b"//!") else b"/// "
            insertion = b"".join(prefix + line + newline + spaces for line in encoded)
        else:
            at = start
            prefix = newline + spaces + b" * "
            insertion = (
                b"/**"
                + prefix
                + prefix.join(encoded)
                + newline
                + spaces
                + b" */"
                + newline
                + spaces
            )
        if at in edits:
            raise ValueError(f"{path}: overlapping documentation for {symbol}")
        edits[at] = insertion
    for at in sorted(edits, reverse=True):
        data = data[:at] + edits[at] + data[at:]
    return data


def parse(root: Path, file: Path, database: Path, context: Path | None, roots: list[str]) -> Node:
    """Parse one file as the main input, never executing compilation database commands."""
    clang = platform_tool("clang++")
    if not clang:
        raise ValueError("clang++ is required for docs-generate")
    directory = root
    flags = ["-std=c++17", *(f"-I{root / name}" for name in roots)]
    if context or (database.is_file() and file.suffix in {".cpp", ".cc", ".cxx"}):
        directory, flags = compilation_context(database, context or file)
    result = run_owned(
        [
            clang,
            *flags,
            "-x",
            "c++",
            "-fsyntax-only",
            "-Wno-pragma-once-outside-header",
            "-Xclang",
            "-ast-dump=json",
            str(file),
        ],
        cwd=directory,
        stdout=subprocess.PIPE,
        timeout=120,
        check=True,
    )
    return dict(json.loads(result.stdout))


def main(root: Path, arguments: list[str]) -> int:
    """Preview by default and preflight the complete selection before applying."""
    parser = argparse.ArgumentParser(prog="forge-ci docs-generate")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    parser.add_argument("--repo", type=Path, default=root)
    parser.add_argument("--file", action="append", default=[], type=Path)
    parser.add_argument("--changed-only", "--changed-files-only", action="store_true")
    parser.add_argument("--context", type=Path, help="Translation unit supplying header flags")
    parser.add_argument("--database", type=Path, help="Path to compile_commands.json")
    args = parser.parse_args(arguments)
    root = args.repo.resolve()
    try:
        config = tomllib.loads((root / "forge-ci.toml").read_text())
        if config.get("language") not in {"cpp", "mixed"}:
            raise ValueError("Expected a C++ or mixed repository")
        native = config["native"]
        roots = native["source_roots"]
        database = root / (
            args.database
            or Path(native.get("build", {}).get("directory", "build/forge-ci"))
            / "compile_commands.json"
        )
        selected = {p for p in sources(root, roots) if p.suffix != ".c"}
        if args.file:
            requested = {root / p for p in args.file}
            if requested - selected:
                raise ValueError("--file must select tracked C++ files inside native source roots")
            selected &= requested
        if args.changed_only:
            changed = subprocess.check_output(
                ["git", "diff", "--name-only", "-z", "--diff-filter=ACMRT", "HEAD", "--"], cwd=root
            )
            selected &= {root / os.fsdecode(p) for p in changed.split(b"\0") if p}
        changes = {}
        for path in sorted(selected):
            before = path.read_bytes()
            tree = parse(root, path, database, root / args.context if args.context else None, roots)
            after = plan(before, tree, path)
            if path.read_bytes() != before:
                raise ValueError(f"{path} changed during analysis")
            if before != after:
                changes[path] = (before, after)
        for path, (before, after) in changes.items():
            relative = str(path.relative_to(root))
            if not args.apply:
                sys.stdout.writelines(
                    difflib.unified_diff(
                        before.decode().splitlines(True),
                        after.decode().splitlines(True),
                        "a/" + relative,
                        "b/" + relative,
                    )
                )
                continue
            with tempfile.TemporaryDirectory(dir=path.parent) as work:
                candidate = Path(work) / "source"
                candidate.write_bytes(after)
                candidate.chmod(stat.S_IMODE(path.stat().st_mode))
                if path.resolve() != path or path.read_bytes() != before:
                    raise ValueError(f"{relative} changed during generation")
                candidate.replace(path)
            print(f"Updated {relative}")
        return 0
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Documentation generation stopped: {exc}", file=sys.stderr)
        return 2
