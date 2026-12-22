"""Link explicitly supported native Termux packages into an isolated environment."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import sysconfig
from importlib import import_module, metadata
from pathlib import Path

from packaging.version import InvalidVersion, Version

PACKAGES = {"numpy": "numpy", "scipy": "scipy", "pillow": "PIL", "pyzmq": "zmq"}


def native_version(dist_info: Path, name: str) -> str:
    """Read the native distribution directly instead of using venv lookup order."""
    version = metadata.PathDistribution(dist_info).metadata.get("Version")
    if not isinstance(version, str) or not version:
        raise ValueError(
            f"Invalid native {name} metadata at {dist_info}. Repair the Termux package."
        )
    try:
        Version(version)
    except InvalidVersion as exc:
        raise ValueError(
            f"Invalid native {name} version at {dist_info}: {version!r}. Repair the Termux package."
        ) from exc
    return version


def link_packages(native_site: Path, site: Path, names: list[str]) -> None:
    """Preflight every destination before linking native packages."""
    sources: list[Path] = []
    for name in names:
        package = native_site / PACKAGES[name]
        distributions = list(native_site.glob(f"{name}-*.dist-info"))
        if not package.is_dir() or len(distributions) != 1:
            raise ValueError(f"Native {name} package or metadata missing")
        native_version(distributions[0], name)
        sources.extend([package, *distributions, *native_site.glob(f"{name}.libs")])
    for source in sources:
        target = site / source.name
        if target.is_symlink():
            if target.resolve() != source.resolve():
                raise ValueError(f"Unexpected symlink at {target}")
        elif target.exists():
            raise ValueError(f"Existing package at {target}; recreate quality environment")
    for source in sources:
        target = site / source.name
        if not target.is_symlink():
            target.symlink_to(source, target_is_directory=True)


def main() -> int:
    """Verify native ABI and append native dependency constraints."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("constraints", type=Path)
    parser.add_argument("packages", nargs="+", choices=sorted(PACKAGES))
    args = parser.parse_args()
    prefix = Path("/data/data/com.termux/files/usr")
    if sys.platform != "android" or Path(sys.base_prefix).resolve() != prefix:
        parser.error("Native linking requires Termux Python")
    if sys.prefix == sys.base_prefix:
        parser.error("Native linking requires an isolated virtual environment")
    if len(set(args.packages)) != len(args.packages):
        parser.error("Duplicate native packages")
    try:
        native_info = json.loads(
            subprocess.check_output(
                [
                    str(prefix / "bin/python"),
                    "-I",
                    "-c",
                    (
                        "import json, sys, sysconfig; "
                        "print(json.dumps([list(sys.version_info[:2]), "
                        "sysconfig.get_config_var('SOABI'), sysconfig.get_path('purelib')]))"
                    ),
                ],
                text=True,
            )
        )
        if native_info[:2] != [
            list(sys.version_info[:2]),
            sysconfig.get_config_var("SOABI"),
        ]:
            raise ValueError("Native Python ABI differs from quality environment")
        native_site = Path(native_info[2]).resolve()
        site = Path(sysconfig.get_path("purelib")).resolve()
        if not native_site.is_relative_to(prefix) or not site.is_relative_to(Path(sys.prefix)):
            raise ValueError("Unexpected native or virtual environment package directory")
        link_packages(native_site, site, args.packages)
        pins = []
        for name in args.packages:
            module = import_module(PACKAGES[name])
            if not Path(module.__file__ or "").resolve().is_relative_to(native_site):
                raise ValueError(f"Unexpected import location for {name}")
            dist_info = next(native_site.glob(f"{name}-*.dist-info"))
            version = native_version(dist_info, name)
            if metadata.version(name) != version:
                raise ValueError(
                    f"Quality environment shadows native {name} {version}. Rerun repository setup."
                )
            pins.append(f"{name}=={version}")
        with args.constraints.open("a", encoding="utf-8") as output:
            for pin in pins:
                print(f"Using native {pin}")
                output.write(pin + "\n")
    except (OSError, ValueError, ImportError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
