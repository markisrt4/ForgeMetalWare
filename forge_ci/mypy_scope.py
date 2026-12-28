"""Run managed mypy against configured entry points owned by the consumer."""

import os
import sys
import tomllib
from pathlib import Path

from mypy import api
from mypy.main import process_options

from forge_ci_engine.source_scope import validation_scope


def scoped_arguments(root: Path, arguments: list[str]) -> list[str]:
    """Let mypy discover configured targets, then intersect source ownership."""
    root = root.resolve()
    previous = Path.cwd()
    try:
        os.chdir(root)
        owned = set(validation_scope(root, root).files)
        policy = root / "forge-ci.toml"
        if policy.is_file() and not any(not arg.startswith("-") for arg in arguments):
            config = tomllib.loads(policy.read_text())
            manifest = root / "pyproject.toml"
            data = tomllib.loads(manifest.read_text()) if manifest.is_file() else {}
            mypy = data.get("tool", {}).get("mypy", {})
            from configparser import ConfigParser

            targets = {"files", "modules", "packages"}.intersection(mypy)
            for name in ("mypy.ini", ".mypy.ini", "setup.cfg"):
                path = root / name
                if path.is_file():
                    ini = ConfigParser(interpolation=None)
                    ini.read(path)
                    if "mypy" in ini:
                        targets = {"files", "modules", "packages"}.intersection(ini["mypy"])
                        break
            if not targets:
                quality = config.get("quality", {})
                roots = quality.get("module_roots") or [quality.get("module_root", ".")]
                arguments = [*arguments, *roots]
        sources, options = process_options(arguments)
        files = set()
        for source in sources:
            if source.path is None:
                raise ValueError("Mypy source has no repository file; configure file targets")
            path = (root / source.path).absolute()
            if path.is_relative_to(root) and path.relative_to(root) in owned:
                files.add(path.relative_to(root).as_posix())
        if not files:
            raise ValueError("No owned mypy inputs; check configured files and scope exclusions")
        # Managed mypy accepts flag-only options and forwarded repository paths.
        flags = [argument for argument in arguments if argument.startswith("-")]
        if options.follow_imports == "normal":
            # Imports remain available for typing, but are not validation entry points.
            flags.append("--follow-imports=silent")
        for argument in arguments:
            if argument.startswith("-"):
                continue
            target = (root / argument).resolve()
            if not any((root / name).is_relative_to(target) for name in files):
                raise ValueError(f"Mypy target has no owned configured inputs: {argument}")
        return [*flags, *sorted(files)]
    finally:
        os.chdir(previous)


def main() -> int:
    """Run mypy using the original strict flags and the resolved file selection."""
    try:
        arguments = scoped_arguments(Path.cwd(), sys.argv[1:])
    except (OSError, ValueError) as exc:
        print(f"Cannot establish mypy source scope: {exc}", file=sys.stderr)
        return 2
    stdout, stderr, status = api.run(arguments)
    print(stdout, end="")
    print(stderr, end="", file=sys.stderr)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
