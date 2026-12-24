"""Expose verified native Termux Ruff to pip without installing another binary."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

from forge_ci.environment import ruff_executable
from forge_ci.verify_tools import check_tool

INSTALLER = "forge-ci-termux"


def native_version() -> str:
    """Use the existing platform policy, not a separate version allowance."""
    if problem := check_tool("ruff"):
        raise ValueError(problem + "; inspect pkg policy ruff; do not install pip Ruff")
    executable = ruff_executable()
    result = subprocess.run(
        [executable, "--version"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return result.stdout.strip().split()[1]


def verify_bridge(site: Path, version: str) -> None:
    """Require one Forge-owned metadata bridge for the actual native version."""
    entries = list(site.glob("ruff-*.dist-info"))
    expected = site / f"ruff-{version}.dist-info"
    if entries != [expected]:
        raise ValueError(
            f"Ruff metadata differs from native {version}: {entries}. "
            "Do not install Ruff with pip on Termux."
        )
    if not expected.is_dir() or expected.is_symlink():
        raise ValueError("Native Ruff bridge must be a real directory")
    if (expected / "INSTALLER").read_text().strip() != INSTALLER:
        raise ValueError("Ruff metadata is not owned by Forge's Termux bridge")
    contents = (expected / "METADATA").read_text()
    if f"Name: ruff\nVersion: {version}\n" not in contents:
        raise ValueError("Native Ruff bridge metadata is inconsistent")


def bridge_metadata(site: Path, version: str) -> bool:
    """Create only dist-info; never overwrite a Python-managed Ruff package."""
    entries = list(site.glob("ruff-*.dist-info"))
    for entry in entries:
        if (
            not entry.is_dir()
            or entry.is_symlink()
            or not (entry / "INSTALLER").is_file()
            or (entry / "INSTALLER").read_text().strip() != INSTALLER
        ):
            raise ValueError(
                f"Conflicting pip-managed Ruff at {entry}. "
                "Resolve the duplicate installation before provisioning."
            )

    try:
        verify_bridge(site, version)
    except (ValueError, OSError):
        pass
    else:
        return False

    for entry in entries:
        shutil.rmtree(entry)

    target = site / f"ruff-{version}.dist-info"
    target.mkdir()
    (target / "METADATA").write_text(
        "Metadata-Version: 2.1\n"
        "Name: ruff\n"
        f"Version: {version}\n"
        "Summary: Verified external Termux Ruff executable\n"
    )
    (target / "WHEEL").write_text(
        "Wheel-Version: 1.0\nGenerator: forge-ci-termux\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    (target / "INSTALLER").write_text(INSTALLER + "\n")
    (target / "RECORD").write_text(
        "".join(
            f"{target.name}/{name},,\n" for name in ("METADATA", "WHEEL", "INSTALLER", "RECORD")
        )
    )
    verify_bridge(site, version)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("constraints", type=Path, nargs="?")
    args = parser.parse_args()

    if sys.platform != "android" or sys.prefix == sys.base_prefix:
        parser.error("Native Ruff bridging requires an isolated Termux environment")
    if not args.verify_only and args.constraints is None:
        parser.error("Provide the temporary constraints file")

    try:
        version = native_version()
        site = Path(sysconfig.get_path("purelib")).resolve()
        if not site.is_relative_to(Path(sys.prefix).resolve()):
            raise ValueError("Unexpected quality environment site-packages")

        if args.verify_only:
            verify_bridge(site, version)
        else:
            changed = bridge_metadata(site, version)
            assert args.constraints is not None
            with args.constraints.open("a", encoding="utf-8") as stream:
                stream.write(f"ruff=={version}\n")
            print(f"Native Ruff {version}: " + ("registered" if changed else "already registered"))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
