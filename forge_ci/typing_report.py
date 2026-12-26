"""Report configured mypy entry points, not inferred import coverage."""

import argparse
import glob
import re
import tomllib
from pathlib import Path

from forge_ci_engine.source_scope import validation_scope


def configured_files(root: Path) -> set[Path]:
    """Expand explicit TOML mypy file targets within the repository."""
    with (root / "pyproject.toml").open("rb") as stream:
        config = tomllib.load(stream).get("tool", {}).get("mypy", {})
    targets = config.get("files")
    if not isinstance(targets, list) or not all(isinstance(item, str) for item in targets):
        raise ValueError("types-report requires an explicit TOML mypy files list")
    if any((root / name).exists() for name in ("mypy.ini", ".mypy.ini")):
        raise ValueError("types-report cannot resolve competing mypy configuration files")
    patterns = config.get("exclude", [])
    if isinstance(patterns, str):
        patterns = [patterns]
    if not isinstance(patterns, list) or any(not isinstance(item, str) for item in patterns):
        raise ValueError("Mypy exclude must be a string or list of patterns")
    owned = validation_scope(root, root).files
    files: set[Path] = set()
    for target in targets:
        if Path(target).is_absolute() or ".." in Path(target).parts:
            raise ValueError("Mypy targets must be repository-relative")
        matches = glob.glob(str(root / target), recursive=True)
        if not matches:
            raise ValueError(f"Unmatched mypy target: {target}")
        selected = [(Path(match).absolute(), Path(match).is_file()) for match in matches]
        for candidate in owned:
            if candidate.suffix not in {".py", ".pyi"}:
                continue
            if any(
                root / candidate == path
                or (
                    not explicit
                    and (root / candidate).is_relative_to(path)
                    and not any(re.search(pattern, candidate.as_posix()) for pattern in patterns)
                )
                for path, explicit in selected
            ):
                files.add(candidate)
    return files


def main() -> int:
    """Print configured entry-point counts grouped by top-level directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    try:
        files = configured_files(args.root.resolve())
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    counts: dict[str, int] = {}
    for path in files:
        group = path.parts[0] if len(path.parts) > 1 else "."
        counts[group] = counts.get(group, 0) + 1
    print("Configured mypy entry points (not verified strict coverage):")
    for group, count in sorted(counts.items()):
        print(f"{group}: {count}")
    print(f"Total: {len(files)}")
    print("Imported modules and per-module overrides are not measured.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
