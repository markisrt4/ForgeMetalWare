"""Report configured mypy entry points, not inferred import coverage."""

import argparse
import glob
import tomllib
from pathlib import Path


def configured_files(root: Path) -> set[Path]:
    """Expand explicit TOML mypy file targets within the repository."""
    with (root / "pyproject.toml").open("rb") as stream:
        config = tomllib.load(stream).get("tool", {}).get("mypy", {})
    targets = config.get("files")
    if not isinstance(targets, list) or not all(isinstance(item, str) for item in targets):
        raise ValueError("types-report requires an explicit TOML mypy files list")
    if any((root / name).exists() for name in ("mypy.ini", ".mypy.ini")):
        raise ValueError("types-report cannot resolve competing mypy configuration files")
    if config.get("exclude") or config.get("exclude_gitignore"):
        raise ValueError("types-report does not yet support mypy discovery exclusions")
    files: set[Path] = set()
    for target in targets:
        if Path(target).is_absolute():
            raise ValueError("Mypy targets must be repository-relative")
        matches = glob.glob(str(root / target), recursive=True)
        if not matches:
            raise ValueError(f"Unmatched mypy target: {target}")
        for match in matches:
            path = Path(match).resolve()
            if not path.is_relative_to(root):
                raise ValueError(f"Mypy target outside repository: {target}")
            candidates = path.rglob("*") if path.is_dir() else [path]
            for candidate in candidates:
                if (
                    candidate.is_file()
                    and candidate.suffix in {".py", ".pyi"}
                    and not candidate.is_symlink()
                    and candidate.resolve().is_relative_to(root)
                    and not {"__pycache__", "site-packages"}.intersection(
                        candidate.relative_to(root).parts
                    )
                    and not any(part.startswith(".") for part in candidate.relative_to(root).parts)
                ):
                    files.add(candidate.relative_to(root))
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
