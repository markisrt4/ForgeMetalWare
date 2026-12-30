"""Report a deterministic quality environment fingerprint without network access."""

import argparse
import ast
import json
import os
import shutil
import sys
import tempfile
import tomllib
from importlib import metadata, util
from importlib.machinery import PathFinder
from pathlib import Path

from forge_ci.environment import baseline_path, in_host_runtime, is_termux
from forge_ci_engine.environment import fingerprint as environment_fingerprint
from forge_core.clipboard import clipboard_command
from forge_core.qualification import provisioned_extras as provisioned_extras  # noqa: PLC0414
from forge_core.quality_environment import setup_action
from forge_core.toolchain import tool_versions


def fingerprint(
    root: Path,
    *,
    tools: dict[str, str] | None = None,
    selection: tuple[str, ...] | None = None,
) -> str:
    """Bind local receipts and editable-install reuse to the same setup requirements."""
    from forge_ci.consumer_policy import provisioning_inputs

    return environment_fingerprint(
        root, tools=tools, selection=selection, provisioning=provisioning_inputs
    )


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
    for package in (
        "forge_ci",
        "forge_ci_engine",
        "forge_core",
        "forge_release",
        "forge_audit",
        "forge_design",
    ):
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
                if spec and spec.name != name and parts:
                    # Compatibility shims replace sys.modules entries. Locate the
                    # file a fresh import would load from the active package.
                    parent = util.find_spec(name.rpartition(".")[0])
                    locations = parent.submodule_search_locations if parent else None
                    spec = PathFinder.find_spec(name, locations) if locations else None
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

    repair = (
        f'Inspect installed files: "{sys.executable}" -m pip show -f forge-ci'
        if installed == expected
        else f'Repair: "{sys.executable}" -m pip install --no-deps -e .'
    )
    print(
        f"Error: Forge CI installation does not match the checkout. "
        f"Expected {expected}, installed {installed}. "
        f"{repair}"
    )
    print(f"Python: {sys.executable}")
    print(f"Module: {Path(__file__).resolve()}")
    if installed == expected:
        print(f"Checkout: {root.resolve()}")
        print("Compare the editable project location with this checkout.")
        print("If stale files shadow the checkout, rebuild the dedicated quality environment.")
    print("Restart the CLI after repair.")
    return 1


def report_version(root: Path) -> int:
    """Identify the interpreter, launcher and distribution without requiring setup."""
    from forge_core.platform import tool_version

    print(f"forge-ci {tool_version()}")
    print(f"Python: {sys.executable}")
    print(f"Module: {Path(__file__).resolve()}")
    print(f"Launcher: {shutil.which('forge-ci') or sys.argv[0]}")
    if runtime := os.environ.get("FORGE_PLATFORM_VERSION"):
        print(f"Platform: {runtime}")
        if runtime != tool_version():
            print("Stale launcher or installation. Inspect forge doctor and refresh the runtime.")
            return 1
    return verify_checkout_version(root)


def current_install(root: Path, selection: tuple[str, ...]) -> bool:
    """Reuse only a verified editable checkout with unchanged provisioning inputs."""
    from forge_ci.revisions import check

    try:
        if provisioned_extras(root) != selection:
            return False
        receipt = baseline_path(root, Path(sys.prefix)).read_text().splitlines()
        if receipt[0] != fingerprint(root, selection=selection):
            return False
        project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
        installed = metadata.distribution(project["name"])
        direct = json.loads(installed.read_text("direct_url.json") or "{}")
        if not direct.get("dir_info", {}).get("editable") or direct.get("url") != root.as_uri():
            return False
        if "version" in project and installed.version != project["version"]:
            return False
        return check(root, context="quality", extras=selection)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, ImportError):
        return False


def project_required(root: Path) -> bool:
    """Require project qualification for consumers declaring dependencies or setup."""
    policy = root / "forge-ci.toml"
    settings = tomllib.loads(policy.read_text()) if policy.is_file() else {}
    if settings.get("language", "python") not in {"python", "mixed"}:
        return False
    manifest = root / "pyproject.toml"
    data = tomllib.loads(manifest.read_text()) if manifest.is_file() else {}
    project = data.get("project", {})
    consumer = settings.get("consumer", {})
    return bool(
        data.get("dependency-groups", {}).get("forge-runtime")
        or project.get("dependencies")
        or consumer.get("extras")
        or consumer.get("provision")
        or consumer.get("setup")
        or (project.get("name") and settings.get("profile") != "application")
    )


def main() -> int:
    """Report drift or explicitly record a successfully provisioned environment."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record", action="store_true")
    mode.add_argument("--require-baseline", action="store_true")
    parser.add_argument("--project", action="store_true")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--extra", action="append")
    selection.add_argument("--no-extras", action="store_true")
    args = parser.parse_args()
    if args.project and not args.record:
        parser.error("--project requires --record")
    if (args.extra or args.no_extras) and not args.project:
        parser.error("Select extras with --record --project")
    root = Path.cwd()
    status = host_readiness()
    if status:
        return status
    status = verify_checkout_version(root)
    if status:
        return status
    tools = tool_versions()
    action = setup_action(root)
    from forge_ci.revisions import check, selected_extras

    try:
        extras = None
        if args.project:
            extras = selected_extras(root, [] if args.no_extras else args.extra)
        elif not args.record:
            extras = provisioned_extras(root)
        required = project_required(root)
        if extras is not None:
            print("Project dependencies: " + (", ".join(extras) or "base only"))
            if not check(root, context="quality", extras=extras):
                return 1
        elif action == "setup":
            print("Tool-only environment. Run forge-ci setup for project dependencies.")
        else:
            print(f"Tool-only environment. Refresh with forge-ci {action}.")
        digest = (
            fingerprint(root, tools=tools)
            if extras is None
            else fingerprint(root, tools=tools, selection=extras)
        )
    except (OSError, ValueError, AttributeError, TypeError) as error:
        print(
            f"Cannot qualify dependency selection: {error}. Review forge-ci.toml and run forge-ci {action}."
        )
        return 1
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
                if extras is not None:
                    stream.write(json.dumps(extras) + "\n")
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
        if required and extras is None:
            print(
                f"Incomplete project provisioning. Run forge-ci {action} or forge init --provision."
            )
            drifted = True
        elif baseline.read_text().partition("\n")[0] != digest:
            drifted = True
            print(
                "Environment drift detected. Review dependencies, constraints and tools, "
                f"then run forge-ci {action}."
            )
        else:
            print("Environment matches provisioning baseline.")
    else:
        drifted = True
        print(f"No provisioning baseline. Run forge-ci {action} or forge init --provision.")
    print(f"Python: {sys.executable}")
    for name, version in tools.items():
        print(f"Tool {name}: {version}")
    print(f"Environment fingerprint: {digest}")
    return int(args.require_baseline and drifted)


if __name__ == "__main__":
    raise SystemExit(main())

__all__ = ["fingerprint", "host_readiness", "main"]
