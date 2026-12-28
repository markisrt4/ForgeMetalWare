"""Report a deterministic quality environment fingerprint without network access."""

import argparse
import ast
import os
import shutil
import sys
import tempfile
import tomllib
from importlib import metadata, util
from pathlib import Path

from forge_ci.environment import baseline_path, in_host_runtime, is_termux
from forge_ci_engine.environment import fingerprint
from forge_core.clipboard import clipboard_command
from forge_core.toolchain import tool_versions


def host_readiness() -> int:
    """Report host capabilities without installing or changing anything."""
    missing = [name for name in ("python", "git") if shutil.which(name) is None]
    for name in missing:
        print(f"Required host executable unavailable: {name}")
    if clipboard_command() is None and not os.environ.get("FORGE_CLIPBOARD_SOCKET"):
        print("Optional clipboard backend unavailable; diagnostic logs remain usable.")
    if not is_termux() and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        absent = [name for name in ("xvfb-run", "xauth") if shutil.which(name) is None]
        if absent:
            print("Optional headless GUI tools unavailable: " + ", ".join(absent))
    network = [name for name in ("ping", "dig", "nmap") if shutil.which(name) is None]
    if network:
        print("Optional network tools unavailable: " + ", ".join(network))
    if missing:
        print("Run Forge CI scripts/provision_host.sh explicitly to repair prerequisites.")
    return int(bool(missing))


def checkout_source_drift(root: Path) -> list[str]:
    """Compare installed engine sources with the checkout, including same-version builds."""
    drift = []
    for package in ("forge_ci", "forge_ci_engine", "forge_core", "forge_release"):
        source = root / package
        if not source.is_dir():
            continue
        for path in sorted(source.rglob("*.py")):
            relative = path.relative_to(source)
            parts = list(relative.with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            name = ".".join([package, *parts])
            try:
                spec = util.find_spec(name)
            except (ImportError, ValueError):
                spec = None
            if path.name == "__init__.py" and spec and not spec.origin:
                # A namespace parent can replace a docstring-only initializer.
                body = ast.parse(path.read_text(encoding="utf-8")).body
                if not body or (
                    len(body) == 1
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)
                ):
                    continue
            target = Path(spec.origin) if spec and spec.origin else None
            if (
                target is None
                or not target.is_file()
                or (target.resolve() != path.resolve() and target.read_bytes() != path.read_bytes())
            ):
                drift.append(f"{package}/{relative}")
    return drift


def verify_checkout_version(root: Path) -> int:
    """Reject stale Forge CI installations when validating its own checkout."""
    project_file = root / "pyproject.toml"
    if not project_file.is_file():
        return 0

    try:
        project = tomllib.loads(project_file.read_text(encoding="utf-8")).get("project", {})
    except (OSError, ValueError) as exc:
        print(f"Cannot read project metadata: {exc}")
        return 1

    if project.get("name") != "forge-ci":
        return 0

    expected = project.get("version")
    if not isinstance(expected, str) or not expected:
        print("Forge CI checkout has no declared version.")
        return 1

    try:
        installed = metadata.version("forge-ci")
    except metadata.PackageNotFoundError:
        installed = "not installed"

    print(f"Forge CI checkout version: {expected}")
    print(f"Forge CI installed version: {installed}")

    if installed == expected:
        try:
            drift = checkout_source_drift(root)
        except OSError as exc:
            print(f"Cannot compare installed engine sources: {exc}")
            return 1
        if not drift:
            return 0
        print("Installed engine source differs from checkout:")
        for path in drift[:10]:
            print(f"  {path}")
        if len(drift) > 10:
            print(f"  ... {len(drift) - 10} more files")

    print(
        f"Error: Forge CI installation does not match the checkout. "
        f"Expected {expected}, installed {installed}. "
        f'Repair: "{sys.executable}" -m pip install --no-deps -e .'
    )
    print(f"Python: {sys.executable}")
    print(f"Module: {Path(__file__).resolve()}")
    print("Repair the selected environment from the checkout:")
    print(f'  "{sys.executable}" -m pip install --no-deps -e .')
    return 1


def main() -> int:
    """Report drift or explicitly record a successfully provisioned environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record", action="store_true")
    mode.add_argument("--require-baseline", action="store_true")
    args = parser.parse_args()
    root = Path.cwd()
    status = host_readiness()
    if status:
        return status
    status = verify_checkout_version(root)
    if status:
        return status
    tools = tool_versions()
    digest = fingerprint(root, tools=tools)
    baseline = baseline_path(root, Path(sys.prefix))
    if baseline.is_symlink() or (baseline.exists() and not baseline.is_file()):
        print(f"Unsafe environment baseline: {baseline}")
        return 1
    drifted = False
    if args.record:
        if sys.prefix == sys.base_prefix or in_host_runtime():
            parser.error("Recording requires a dedicated project virtual environment")
        # Replace the receipt atomically instead of exposing a partial fingerprint.
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=baseline.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(digest + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        try:
            temporary.replace(baseline)
        finally:
            temporary.unlink(missing_ok=True)
        print("Environment baseline recorded.")
    elif baseline.is_file():
        if baseline.read_text().strip() != digest:
            drifted = True
            print("Environment drift detected; review forge-ci doctor and setup-tools.")
        else:
            print("Environment matches provisioning baseline.")
    else:
        drifted = True
        print("No provisioning baseline; run forge-ci setup-tools.")
    print(f"Python: {sys.executable}")
    for name, version in tools.items():
        print(f"Tool {name}: {version}")
    print(f"Environment fingerprint: {digest}")
    return int(args.require_baseline and drifted)


if __name__ == "__main__":
    raise SystemExit(main())

__all__ = ["fingerprint", "host_readiness", "main"]
