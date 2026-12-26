"""Validate Python module size without modifying source files."""

import argparse
import tomllib
from pathlib import Path


def main() -> int:
    """Report modules exceeding the configured physical line limit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, action="append", required=True)
    parser.add_argument("--repository-root", type=Path)
    parser.add_argument("--scope-root", type=Path)
    parser.add_argument("--max-lines", type=int, default=500)
    parser.add_argument("--advisory", action="store_true")
    parser.add_argument("--exceptions", type=Path)
    args = parser.parse_args()
    roots = [path.resolve() for path in args.root]
    base = args.repository_root.resolve() if args.repository_root else roots[0]
    if (
        args.max_lines < 1
        or any(not path.is_dir() or not path.is_relative_to(base) for path in roots)
        or any(
            path.is_relative_to(other) or other.is_relative_to(path)
            for index, path in enumerate(roots)
            for other in roots[:index]
        )
    ):
        parser.error("Require an existing source directory and positive line limit")
    exceptions: dict[str, int] = {}
    if args.exceptions is not None:
        try:
            with args.exceptions.open("rb") as stream:
                entries = tomllib.load(stream)
            for name, entry in entries.items():
                if (
                    not isinstance(entry, dict)
                    or set(entry) != {"max_lines", "reason"}
                    or type(entry["max_lines"]) is not int
                    or entry["max_lines"] <= args.max_lines
                    or not isinstance(entry["reason"], str)
                    or not entry["reason"].strip()
                    or Path(name).is_absolute()
                    or not any((base / name).resolve().is_relative_to(root) for root in roots)
                    or not (base / name).is_file()
                    or (base / name).is_symlink()
                    or (base / name).suffix != ".py"
                    or Path(name).as_posix() != name
                    or ".." in Path(name).parts
                ):
                    parser.error(f"Invalid module exception: {name}")
                exceptions[name] = entry["max_lines"]
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    from forge_ci_engine.source_scope import validation_files

    failed = False
    for root in roots:
        try:
            files = validation_files(root, args.scope_root, suffixes=(".py",))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        for path in files:
            if {"__pycache__", "unit_test"}.intersection(path.relative_to(root).parts):
                continue
            if path.is_symlink():
                continue
            with path.open(encoding="utf-8") as source:
                count = sum(1 for _ in source)
            limit = exceptions.get(path.relative_to(base).as_posix(), args.max_lines)
            if count > limit:
                prefix = "WARN " if args.advisory else ""
                print(f"{prefix}{path}: {count} lines (limit {limit})")
                if not args.advisory:
                    failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
