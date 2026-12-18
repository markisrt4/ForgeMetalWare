"""Preserve pip dependency checks with narrowly verified Termux exceptions."""

import importlib
import platform
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path


def native_compatible(name: str, version: str) -> bool:
    """Verify native package ownership, ABI and importability."""
    if sys.platform != "android":
        return False
    prefix = Path(sys.base_prefix).resolve()
    if prefix != Path("/data/data/com.termux/files/usr"):
        return False
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", name):
        return False
    try:
        dist = metadata.distribution(name)
        if dist.version != version:
            return False
        abi = f"cp{sys.version_info.major}{sys.version_info.minor}"
        tag = f"Tag: {abi}-{abi}-android_{platform.machine()}"
        if tag not in (dist.read_text("WHEEL") or "").splitlines():
            return False
        module = importlib.import_module({"pillow": "PIL", "pyzmq": "zmq"}.get(name.lower(), name))
        filename = Path(module.__file__ or "").resolve()
        if not filename.is_file() or not filename.is_relative_to(prefix):
            return False
        owner = subprocess.check_output(["dpkg-query", "-S", str(filename)], text=True).strip()
        return owner == f"python-{name.lower()}: {filename}"
    except (ImportError, OSError, ValueError, subprocess.CalledProcessError):
        return False


def main() -> int:
    """Reject every pip failure except verified native platform mismatches."""
    result = subprocess.run(
        [sys.executable, "-m", "pip", "check"],
        capture_output=True,
        text=True,
        check=False,
    )
    print(result.stdout, end="")
    print(result.stderr, end="", file=sys.stderr)
    if result.returncode == 0:
        return 0
    if result.returncode != 1 or result.stderr.strip():
        return 1
    lines = result.stdout.splitlines()
    if not lines:
        return 1
    for line in lines:
        match = re.fullmatch(r"(\S+) (\S+) is not supported on this platform", line)
        if match is None or not native_compatible(*match.groups()):
            return 1
    print("Verified Termux-native platform tag exceptions.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
