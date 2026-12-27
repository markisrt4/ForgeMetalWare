"""Maintain only a verifiably private pip in the selected quality interpreter."""

import os
import subprocess
import sys
from importlib import metadata, util
from pathlib import Path

from forge_core.toolchain import is_termux


def private_pip(prefix: Path, dist: metadata.Distribution, origin: Path) -> bool:
    """Require local imports, metadata and uninstall targets before replacing pip."""
    if prefix == Path(sys.base_prefix).resolve() or not (prefix / "pyvenv.cfg").is_file():
        return False
    try:
        package = Path(str(dist.locate_file("pip/__init__.py"))).resolve(strict=True)
        if package != origin.resolve(strict=True) or not package.is_relative_to(prefix):
            return False
        files = dist.files
        if not files or (dist.read_text("INSTALLER") or "").strip() != "pip":
            return False
        recorded = set()
        for entry in files:
            path = Path(str(dist.locate_file(entry)))
            resolved = path.resolve()
            if not resolved.is_relative_to(prefix) or path.is_symlink():
                return False
            if path.exists() and path.stat().st_nlink != 1:
                return False
            recorded.add(resolved)
        if package not in recorded or not any(
            p.name == "METADATA" and p.parent.name.startswith("pip-") and p.is_file()
            for p in recorded
        ):
            return False
        if is_termux():
            if any(c in str(prefix) for c in "*?[]"):
                return False
            # A failed package database query is not proof of private ownership.
            result = subprocess.run(
                ["dpkg-query", "-S", str(prefix) + "/*"],
                env=dict(os.environ, LC_ALL="C"),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            return (
                result.returncode == 1
                and not result.stdout
                and result.stderr.strip()
                == f"dpkg-query: no path found matching pattern {prefix}/*"
            )
        return True
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False


def maintain() -> int:
    """Refresh once per bootstrap installation or during an explicit tool update."""
    prefix = Path(sys.prefix).resolve()
    try:
        dist = metadata.distribution("pip")
    except metadata.PackageNotFoundError:
        print("pip unavailable | upgrade skipped (no distribution metadata)", file=sys.stderr)
        return 1
    version = dist.version
    spec = util.find_spec("pip")
    stamp = prefix / ".forge-pip-version"
    if (
        not spec
        or not spec.origin
        or not private_pip(prefix, dist, Path(spec.origin))
        or stamp.is_symlink()
        or (stamp.exists() and (not stamp.is_file() or stamp.stat().st_nlink != 1))
    ):
        print(f"pip {version} | upgrade skipped (system-managed or uncertain ownership)")
        return 0
    if (
        os.getenv("FORGE_CI_PIP_MODE") == "auto"
        and stamp.is_file()
        and stamp.read_text().strip() == version
    ):
        print(f"pip {version} | upgrade skipped (unchanged provisioning)")
        return 0
    env = dict(os.environ, PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_CONFIG_FILE=os.devnull)
    print(f"pip {version} | checking isolated environment", flush=True)
    status = subprocess.call(
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "--no-input",
            "install",
            "--upgrade",
            "pip",
        ],
        env=env,
    )
    if status:
        print(f"pip {version} | upgrade failed", file=sys.stderr)
        return status
    installed = metadata.version("pip")
    stamp.unlink(missing_ok=True)
    with stamp.open("x") as stream:
        stream.write(installed + "\n")
    outcome = (
        f"upgraded from {version}" if installed != version else "upgrade skipped (already current)"
    )
    print(f"pip {installed} | {outcome}")
    return 0


if __name__ == "__main__":
    raise SystemExit(maintain())
