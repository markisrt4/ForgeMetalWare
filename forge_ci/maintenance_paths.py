"""Plan explicit, collision-free renames and reconcile literal references."""

import ast
import os
import re
import tempfile
from fnmatch import fnmatchcase
from pathlib import Path

from forge_ci.publish import git
from forge_ci_engine.source_scope import configured_scope


def inventory(root: Path) -> set[str]:
    """Only regular tracked paths may be rewritten."""
    return {os.fsdecode(p) for p in git(root, "ls-files", "-z").split(b"\0") if p}


def regular(root: Path, name: str) -> Path:
    path = root / name
    if (
        not name
        or path.is_absolute()
        and not path.is_relative_to(root)
        or path.resolve() != path
        or not path.is_file()
        or name != path.relative_to(root).as_posix()
    ):
        raise ValueError(f"Unsafe correction path {name}")
    return path


def python_imports(text: str, old: str, new: str) -> str:
    """Keep local bindings intact for simple imports. Reject unresolved forms."""
    lines = text.splitlines(keepends=True)
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        line = lines[node.lineno - 1]
        token = rf"(?<!\w){re.escape(old)}(?!\w)"
        if not re.search(token, ast.get_source_segment(text, node) or ""):
            continue
        if node.end_lineno != node.lineno or ";" in line or not new.isidentifier():
            raise ValueError(f"Ambiguous import {line.strip()}")
        if isinstance(node, ast.ImportFrom) and node.module and old in node.module.split("."):
            line = re.sub(token, new, line, count=1)
        else:
            if not any(alias.name == old for alias in node.names):
                raise ValueError(f"Ambiguous import {line.strip()}")

            def imported(match: re.Match[str], source: str = line) -> str:
                alias = "" if source[match.end() :].lstrip().startswith("as ") else " as " + old
                return str(match[1]) + new + alias

            line, count = re.subn(rf"(\bimport\s+|,\s*){token}(?!\.)", imported, line)
            if not count:
                raise ValueError(f"Ambiguous import {line.strip()}")
        lines[node.lineno - 1] = line
    result = "".join(lines)
    ast.parse(result)
    return result


def conventions(files: set[Path], styles: dict[str, str]) -> dict[str, str]:
    """Expand repository-relative file or directory patterns into explicit moves."""
    result: dict[str, str] = {}
    paths = files | {parent for path in files for parent in path.parents if parent != Path(".")}
    for pattern, style in styles.items():
        if style not in ("snake_case", "kebab-case"):
            raise ValueError(f"Unsupported naming style {style}")
        for path in sorted(paths):
            if not fnmatchcase(path.as_posix(), pattern) or path.name.startswith("."):
                continue
            stem = path.stem if path in files else path.name
            words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", stem)
            words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", words)
            new = re.sub(r"[-_]+", "_" if style == "snake_case" else "-", words).lower()
            target = path.with_name(new + (path.suffix if path in files else ""))
            if target != path and result.setdefault(str(path), str(target)) != str(target):
                raise ValueError(f"Conflicting naming rules for {path}")
    return result


def rename(root: Path, rules: dict[str, str], styles: dict[str, str] | None = None) -> list[str]:
    """Resolve files and whole directories together before writing anything."""
    if not rules and not styles:
        return []
    files = inventory(root)
    owned = set(configured_scope(root).files)
    rules = {**conventions(owned, styles or {}), **rules}
    moves: dict[str, str] = {}
    references: dict[str, str] = {}
    modules: dict[str, str] = {}
    for old, new in rules.items():
        if any(
            not isinstance(p, str)
            or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", p)
            or set(p.split("/")) & {".", "..", ".git"}
            for p in (old, new)
        ):
            raise ValueError("Unsafe rename")
        if (
            "forge-maintenance.toml" in (old, new)
            or old == new
            or Path(old).parent != Path(new).parent
        ):
            raise ValueError("Rename within one directory at a time")
        matches = {p for p in files if p == old or p.startswith(old + "/")}
        if not matches:
            if any(p == new or p.startswith(new + "/") for p in files):
                continue
            raise ValueError(f"Missing rename source {old}")
        if matches & moves.keys() or any(
            p.casefold() == new.casefold() or p.casefold().startswith(new.casefold() + "/")
            for p in files - matches
        ):
            raise ValueError(f"Rename collision {new}")
        if old in files and Path(old).suffix != Path(new).suffix:
            raise ValueError("Cannot change file type")
        for p in matches:
            if Path(p) not in owned:
                raise ValueError(f"Excluded rename {p}")
            regular(root, p)
            moves[p] = new + p[len(old) :]
        a, b = Path(old).name, Path(new).name
        if any(a in Path(p).parts for p in files - matches) or a in references:
            raise ValueError(f"Ambiguous reference {a}")
        references[a] = b
        if old.endswith(".py") or any(p.endswith(".py") for p in matches):
            key = Path(a).stem
            if any(
                key in (*Path(p).parent.parts, Path(p).stem)
                for p in files - matches
                if p.endswith(".py")
            ):
                raise ValueError(f"Ambiguous module {key}")
            modules[key] = Path(b).stem
    if not moves:
        return []
    if (
        len({v.casefold() for v in references.values()}) != len(references)
        or len({p.casefold() for p in moves.values()}) != len(moves)
        or set(references) & set(references.values())
    ):
        raise ValueError("Overlapping rename targets")
    pattern = re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, references)) + r")(?![\w-])")
    for name in sorted(files - {"forge-maintenance.toml"}):
        path = regular(root, name)
        raw = path.read_bytes()
        if b"\0" in raw:
            continue
        text = raw.decode()
        for key, value in modules.items():
            if key in text and name.endswith((".py", ".pyi")):
                text = python_imports(text, key, value)
            elif name.endswith((".toml", ".cfg", ".ini", ".yaml", ".yml", ".sh", ".md", ".rst")):
                text = re.sub(rf"(?<![\w-]){re.escape(key)}(?=[.:](?!py\b)\w)", value, text)

        def replace(match: re.Match[str], text: str = text, name: str = name) -> str:
            before = text[: match.start()]
            after = text[match.end() :]
            prefix = re.split(r"""[\s'"(<]""", before)[-1]
            if "://" in prefix:
                raise ValueError(f"Ambiguous external reference in {name}")
            if "/" not in before[-1:] + after[:1] and "." not in match[0]:
                if name.endswith((".py", ".pyi")) and not before.endswith(("'", '"')):
                    return match[0]
                if not before.endswith(("'", '"', "(", " ", "=")):
                    raise ValueError(f"Ambiguous reference in {name}")
            return references[match[0]]

        updated = pattern.sub(replace, text)
        if updated.encode() != raw:
            if Path(name) not in owned:
                raise ValueError(f"Reference outside correction scope {name}")
            path.write_bytes(updated.encode())
    with tempfile.TemporaryDirectory(dir=root) as directory:
        for i, (source, target) in enumerate(moves.items()):
            temp = Path(directory) / str(i)
            (root / source).rename(temp)
            (root / target).parent.mkdir(parents=True, exist_ok=True)
            temp.rename(root / target)
    return [f"{a} -> {b}" for a, b in moves.items()]
