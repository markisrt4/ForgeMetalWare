"""Extract conservative forward declaration candidates from Clang JSON AST."""

import json
import subprocess
from pathlib import Path
from typing import Any

from forge_ci.optimize_declarations import Declaration


def extract_records(tree: dict[str, Any], header: Path) -> set[Declaration]:
    """Collect explicit namespace-scope records defined in the selected header.

    Skip templates, anonymous and inline namespaces, macro locations, nested
    records, and declarations carrying attributes.
    """
    target = header.resolve()
    records: set[Declaration] = set()
    current_file: Path | None = None

    def visit(node: dict[str, Any], namespace: tuple[str, ...], allowed: bool) -> None:
        nonlocal current_file
        location = node.get("loc", {})
        if "file" in location:
            current_file = Path(location["file"]).resolve()
        kind = node.get("kind")
        children = node.get("inner", [])
        if kind == "NamespaceDecl":
            name = node.get("name")
            allowed = allowed and bool(name) and not node.get("isInline", False)
            if name:
                namespace = (*namespace, name)
        elif kind == "CXXRecordDecl":
            if (
                allowed
                and current_file == target
                and "offset" in location
                and "includedFrom" not in location
                and not node.get("isImplicit")
                and node.get("completeDefinition")
                and node.get("name")
                and node.get("tagUsed") in {"class", "struct", "union"}
                and not any(child.get("kind", "").endswith("Attr") for child in children)
            ):
                records.add(Declaration(namespace, node["name"], node["tagUsed"]))
            allowed = False
        elif kind != "TranslationUnitDecl":
            allowed = False
        for child in children:
            visit(child, namespace, allowed)

    visit(tree, (), True)
    return records


def scan_header(
    header: Path,
    flags: list[str],
    *,
    compiler: str = "clang++",
    timeout: int = 120,
    cwd: Path | None = None,
) -> set[Declaration]:
    """Parse a standalone header with explicit consumer compilation flags."""
    header = header.resolve()
    result = subprocess.run(
        [
            compiler,
            *flags,
            "-x",
            "c++-header",
            "-fsyntax-only",
            "-Xclang",
            "-ast-dump=json",
            str(header),
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    tree = json.loads(result.stdout)
    if not isinstance(tree, dict) or tree.get("kind") != "TranslationUnitDecl":
        raise ValueError("Unexpected Clang AST root")
    return extract_records(tree, header)
