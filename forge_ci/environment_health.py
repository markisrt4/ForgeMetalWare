"""Report a deterministic quality environment fingerprint without network access."""

import argparse
import hashlib
import json
import os
import shutil
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from forge_ci.clipboard import clipboard_command
from forge_ci.environment import is_termux


def fingerprint(root: Path) -> str:
    """Hash installed distributions and repository configuration."""
    packages = sorted(
        (
            dist.metadata["Name"].lower(),
            dist.version,
            hashlib.sha256(
                (dist.read_text("direct_url.json") or "").encode()
            ).hexdigest(),
        )
        for dist in metadata.distributions()
        if dist.metadata["Name"]
    )
    configuration = {}
    names = ["pyproject.toml", "forge-ci.toml"]
    policy = root / "forge-ci.toml"
    if policy.is_file():
        with policy.open("rb") as stream:
            constraints = tomllib.load(stream).get("environment", {}).get("constraints")
        if isinstance(constraints, str):
            target = (root / constraints).resolve()
            if target.is_relative_to(root.resolve()) and target.is_file():
                names.append(constraints)
    for name in names:
        path = root / name
        if path.is_file():
            configuration[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    payload = {
        "python": sys.version,
        "prefix": sys.prefix,
        "packages": packages,
        "configuration": configuration,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def host_readiness() -> int:
    """Report host capabilities without installing or changing anything."""
    missing = [name for name in ("python", "git") if shutil.which(name) is None]
    for name in missing:
        print(f"Required host executable unavailable: {name}")
    if clipboard_command() is None and not os.environ.get("FORGE_CLIPBOARD_SOCKET"):
        print("Optional clipboard backend unavailable; diagnostic logs remain usable.")
    if not is_termux() and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        absent = [
            name for name in ("xvfb-run", "xauth") if shutil.which(name) is None
        ]
        if absent:
            print("Optional headless GUI tools unavailable: " + ", ".join(absent))
    network = [
        name for name in ("ping", "dig", "nmap") if shutil.which(name) is None
    ]
    if network:
        print("Optional network tools unavailable: " + ", ".join(network))
    if missing:
        print("Run Forge CI scripts/provision_host.sh explicitly to repair prerequisites.")
    return int(bool(missing))


def main() -> int:
    """Report drift or explicitly record a successfully provisioned environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    root = Path.cwd()
    status = host_readiness()
    if status:
        return status
    digest = fingerprint(root)
    key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()
    baseline = Path(sys.prefix) / f".forge-environment-{key}.sha256"
    if args.record:
        if sys.prefix == sys.base_prefix:
            parser.error("Recording requires a dedicated virtual environment")
        baseline.write_text(digest + "\n", encoding="utf-8")
        print("Environment baseline recorded.")
    elif baseline.is_file():
        if baseline.read_text().strip() != digest:
            print("Environment drift detected; review forge-ci doctor and setup-tools.")
        else:
            print("Environment matches provisioning baseline.")
    else:
        print("No provisioning baseline; run forge-ci setup-tools.")
    print(f"Python: {sys.executable}")
    print(f"Environment fingerprint: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
