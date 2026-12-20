"""Recognize verified native Termux wheel metadata without ignoring dependencies."""

import re
import subprocess
import sys
import sysconfig
from importlib import metadata
from pathlib import Path

from forge_ci.native_packages import PACKAGES


def native_tag_mismatch(line: str) -> bool:
    """Accept only known native packages with matching legacy Android ABI tags."""
    if sys.platform != "android":
        return False
    match = re.fullmatch(r"([a-z0-9]+) (\S+) is not supported on this platform", line)
    if match is None:
        return False
    name, version = match.groups()
    if name not in PACKAGES:
        return False
    prefix = Path("/data/data/com.termux/files/usr")
    if Path(sys.base_prefix).resolve() != prefix:
        return False
    abi = f"cp{sys.version_info.major}{sys.version_info.minor}"
    if sysconfig.get_config_var("SOABI") != (
        f"cpython-{sys.version_info.major}{sys.version_info.minor}-aarch64-linux-android"
    ):
        return False
    try:
        dist = metadata.distribution(name)
        if dist.version != version:
            return False
        wheel = dist.read_text("WHEEL") or ""
        tags = [row for row in wheel.splitlines() if row.startswith("Tag: ")]
        if tags != [f"Tag: {abi}-{abi}-android_aarch64"]:
            return False
        native_site = (
            prefix
            / f"lib/python{sys.version_info.major}.{sys.version_info.minor}"
            / "site-packages"
        )
        files = dist.files or ()
        records = [item for item in files if str(item).endswith(".dist-info/WHEEL")]
        if len(records) != 1 or not Path(
            str(dist.locate_file(records[0]))
        ).resolve().is_relative_to(native_site):
            return False
        probe = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                (
                    "import importlib, pathlib, sys; "
                    "m = importlib.import_module(sys.argv[1]); "
                    "sys.exit(not pathlib.Path(m.__file__).resolve().is_relative_to(sys.argv[2]))"
                ),
                PACKAGES[name],
                str(native_site),
            ],
            capture_output=True,
            check=False,
        )
        return probe.returncode == 0
    except (OSError, ValueError, metadata.PackageNotFoundError):
        return False


def check_dependencies(pip: list[str]) -> None:
    """Preserve pip failures except verified native platform-tag diagnostics."""
    if sys.platform != "android":
        subprocess.run([*pip, "check"], check=True)
        return
    result = subprocess.run([*pip, "check"], capture_output=True, text=True, check=False)
    lines = result.stdout.splitlines()
    if (
        result.returncode == 1
        and not result.stderr.strip()
        and lines
        and all(native_tag_mismatch(line) for line in lines)
    ):
        for line in lines:
            print(f"Verified native Termux compatibility: {line}")
        return
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)
    result.check_returncode()


def main() -> int:
    """Verify dependencies using the active Python environment."""
    import sys

    try:
        check_dependencies([sys.executable, "-I", "-m", "pip"])
    except subprocess.CalledProcessError as exc:
        return exc.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
