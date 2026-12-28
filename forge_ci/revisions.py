# SPDX-License-Identifier: MIT
"""Inspect and synchronize Python dependencies without importing their code."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass, replace
from importlib import metadata
from pathlib import Path
from urllib.parse import urlsplit

# Direct execution under a selected interpreter uses -I and has no package path.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from forge_ci.revision_sources import git_source, local_path, wheel_source
from forge_core.archive_provenance import archive_digest
from forge_core.qualification import normalize_extras

COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.IGNORECASE)
DIRECT = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9_.-]*)(?:\[[A-Za-z0-9_.-]+(?:,[A-Za-z0-9_.-]+)*\])?\s*@\s*(\S+)"
)


@dataclass(frozen=True)
class Dependency:
    """An active declaration and its installation target."""

    name: str
    target: str
    version: str = ""
    source: str = ""
    revision: str = ""
    optional: bool = False
    project_requirement: bool = False
    archive_sha256: str = ""


@dataclass
class Status:
    """Installed metadata and the outcome of comparing it to a declaration."""

    name: str
    expected: str
    result: str = "missing"
    version: str = ""
    revision: str = ""
    provenance: str = "unknown"
    location: str = ""
    source: str = ""
    editable: bool = False
    optional: bool = False


def normalize(name: str) -> str:
    """Normalize a Python distribution name according to PEP 503."""
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_requirement(value: str, *, optional: bool, extras: tuple[str, ...]) -> Dependency | None:
    """Read PEP 508 declarations and require full commit IDs for VCS sources."""
    direct = DIRECT.fullmatch(value)
    version = ""
    if direct:
        name, url = direct.groups()
    else:
        from packaging.requirements import InvalidRequirement, Requirement

        try:
            requirement = Requirement(value)
        except InvalidRequirement:
            raise ValueError("Invalid Python dependency declaration") from None
        environment = {"platform_system": "Android"} if is_termux() else {}
        if requirement.marker and not any(
            requirement.marker.evaluate({**environment, "extra": extra})
            for extra in extras or ("",)
        ):
            return None
        name, url = requirement.name, requirement.url
        version = str(requirement.specifier)
        extra_suffix = f"[{','.join(sorted(requirement.extras))}]" if requirement.extras else ""
        value = f"{name}{extra_suffix} @ {url}" if url else f"{name}{extra_suffix}{version}"
    source = revision = archive_sha256 = ""
    if url:
        if url.startswith("git+"):
            repository, _, revision = url[4:].rpartition("@")
            if not COMMIT.fullmatch(revision):
                raise ValueError(f"{name} requires an exact Git commit")
            source = git_source(repository, declaration=True)
        elif urlsplit(url).scheme == "https":
            source, archive_sha256 = wheel_source(url)
        else:
            source = local_path(url).as_uri()
        if any(char.isspace() or ord(char) < 32 for char in url):
            raise ValueError(f"Invalid source for {name}")
    return Dependency(
        normalize(name),
        value,
        version,
        source,
        revision.lower(),
        optional,
        archive_sha256=archive_sha256,
    )


def is_termux() -> bool:
    """Detect Android's Termux Python environment."""
    return bool(os.environ.get("TERMUX_VERSION") or "/com.termux/" in os.environ.get("PREFIX", ""))


def selected_extras(
    root: Path,
    explicit: list[str] | None = None,
    *,
    config: dict[str, object] | None = None,
) -> tuple[str, ...]:
    """Resolve explicit selections before repository defaults, including base-only."""
    if explicit is None:
        policy = root / "forge-ci.toml"
        if config is None:
            config = tomllib.loads(policy.read_text()) if policy.is_file() else {}
        consumer = config.get("consumer", {})
        if not isinstance(consumer, dict):
            raise ValueError("Expected a [consumer] table in forge-ci.toml")
        values = consumer.get("extras", [])
    else:
        values = explicit
    return normalize_extras(values)


def setup_extras(root: Path, explicit: list[str] | None) -> tuple[str, ...]:
    """Keep the legacy quality tool request separate from PEP 621 extras."""
    extras = selected_extras(root, explicit)
    if explicit and "quality" in extras:
        with (root / "pyproject.toml").open("rb") as stream:
            project = tomllib.load(stream).get("project", {})
        if "quality" not in project.get("optional-dependencies", {}):
            # Setup already provisions the pinned tools on every platform.
            return tuple(name for name in extras if name != "quality")
    return extras


def declarations(root: Path, extras: tuple[str, ...] = ()) -> dict[str, Dependency]:
    """Load project dependencies and the optional Forge runtime dependency group."""
    if not root.is_dir():
        raise ValueError("Dependency project directory does not exist")
    manifest = root / "pyproject.toml"
    if not manifest.is_file():
        if extras:
            raise ValueError("Selected extras require pyproject.toml")
        return {}
    try:
        with manifest.open("rb") as stream:
            data = tomllib.load(stream)
        project = data.get("project", {})
        groups = data.get("dependency-groups", {})
        optional = project.get("optional-dependencies", {})
        if set(extras) - optional.keys():
            raise ValueError(
                "Unknown project extra: " + ", ".join(sorted(set(extras) - optional.keys()))
            )
        sources = [
            (project.get("dependencies", []), False, True),
            *((optional[key], False, True) for key in extras),
            (groups.get("forge-runtime", []), False, False),
            (groups.get("forge-optional", []), True, False),
        ]
        result: dict[str, Dependency] = {}
        for values, optional_dependency, project_requirement in sources:
            if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                raise ValueError("Dependency declarations must be arrays of PEP 508 strings")
            for value in values:
                dep = parse_requirement(value, optional=optional_dependency, extras=extras)
                if dep is None:
                    continue
                previous = result.get(dep.name)
                if previous and (
                    previous.source,
                    previous.revision,
                    previous.version,
                    previous.archive_sha256,
                ) != (dep.source, dep.revision, dep.version, dep.archive_sha256):
                    raise ValueError(f"Conflicting declarations for {dep.name}")
                if previous is None or (not dep.optional and not previous.project_requirement):
                    result[dep.name] = replace(dep, project_requirement=project_requirement)
        return result
    except (AttributeError, TypeError, tomllib.TOMLDecodeError):
        raise ValueError("Invalid dependency manifest") from None


def git_read(path: Path, *args: str) -> str:
    """Read local Git state without running hooks or printing Git diagnostics."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return subprocess.check_output(
        ["git", "-c", "core.fsmonitor=false", "-C", str(path), *args],
        stderr=subprocess.DEVNULL,
        text=True,
        env=env,
        timeout=10,
    ).strip()


def compare_source(status: Status, dep: Dependency, direct: dict[str, object]) -> str:
    """Compare PEP 610 metadata or inspect an editable checkout in place."""
    url = direct.get("url")
    if not isinstance(url, str) or not url:
        return "invalid-metadata"
    kinds = direct.keys() & {"dir_info", "vcs_info", "archive_info"}
    if len(kinds) != 1:
        return "invalid-metadata"
    if "dir_info" in kinds:
        info = direct["dir_info"]
        if not isinstance(info, dict) or not isinstance(info.get("editable", False), bool):
            return "invalid-metadata"
        status.editable = info.get("editable", False)
        status.provenance = "editable" if status.editable else "local"
        if direct.get("subdirectory") is not None:
            return "unverifiable"
        path = local_path(url)
        status.source = path.as_uri()
        if status.editable:
            if not path.is_dir():
                return "unverifiable"
            try:
                checkout = Path(git_read(path, "rev-parse", "--show-toplevel")).resolve()
                if dep.revision and checkout != path:
                    return "unverifiable"
            except (OSError, subprocess.SubprocessError):
                return (
                    "unverifiable" if dep.revision else compare_version(status, dep, path.as_uri())
                )
            status.revision = git_read(path, "rev-parse", "HEAD")
            if git_read(
                path,
                "status",
                "--porcelain",
                "--untracked-files=normal",
                "--ignore-submodules=none",
            ):
                return "dirty-editable"
            if dep.revision:
                status.source = git_source(git_read(path, "remote", "get-url", "origin"))
                return compare_revision(status, dep, status.source)
        return compare_version(status, dep, path.as_uri()) if not dep.revision else "unverifiable"
    if "vcs_info" in kinds:
        if direct.get("subdirectory") is not None:
            return "unverifiable"
        info = direct["vcs_info"]
        if not isinstance(info, dict) or not isinstance(info.get("vcs"), str):
            return "invalid-metadata"
        if info["vcs"] != "git":
            return "unverifiable" if dep.source else compare_version(status, dep)
        revision = info.get("commit_id")
        if not isinstance(revision, str) or not COMMIT.fullmatch(revision):
            return "invalid-metadata"
        status.revision = revision
        status.provenance = "git"
        if dep.revision:
            status.source = git_source(url)
            return compare_revision(status, dep, status.source)
        return compare_version(status, dep)
    if not isinstance(direct["archive_info"], dict):
        return "invalid-metadata"
    status.provenance = "archive"
    if dep.archive_sha256:
        if urlsplit(url).scheme == "file":
            status.provenance = "local"
        status.source = url
        status.revision = archive_digest(direct["archive_info"])
        if direct.get("subdirectory") is not None:
            return "unverifiable"
        if url != dep.source:
            return "source-mismatch"
        if not status.revision:
            return "unverifiable"
        return "matching" if status.revision == dep.archive_sha256 else "revision-mismatch"
    if urlsplit(url).scheme == "file":
        status.source = local_path(url).as_uri()
        status.provenance = "local"
    return "unverifiable" if dep.revision else compare_version(status, dep, status.source)


def compare_revision(status: Status, dep: Dependency, source: str) -> str:
    """Require both the expected repository and the exact installed Git object."""
    if source != dep.source:
        return "source-mismatch"
    return "matching" if status.revision.lower() == dep.revision else "revision-mismatch"


def compare_version(status: Status, dep: Dependency, source: str = "") -> str:
    """Check a local source URL or a PEP 440 version constraint."""
    if dep.source and dep.source != source:
        return "source-mismatch"
    if dep.version:
        from packaging.specifiers import SpecifierSet
        from packaging.version import Version

        if not SpecifierSet(dep.version).contains(Version(status.version), prereleases=True):
            return "version-mismatch"
    return "matching"


def inspect(dep: Dependency) -> Status:
    """Inspect the distribution selected by the current Python interpreter."""
    status = Status(
        dep.name,
        dep.revision or dep.archive_sha256 or dep.source or dep.version or "installed",
        optional=dep.optional,
    )
    try:
        dist = metadata.distribution(dep.name)
    except metadata.PackageNotFoundError:
        if dep.optional:
            status.result = "optional-missing"
        return status
    try:
        status.version = dist.version or ""
        status.location = str(dist.locate_file(""))
        if not status.version:
            status.result = "invalid-metadata"
            return status
        raw = dist.read_text("direct_url.json")
        if raw is None:
            status.editable = any(
                normalize(link.stem) == dep.name
                for entry in sys.path
                if entry
                for link in Path(entry).glob("*.egg-link")
            )
            if status.editable and dep.source:
                status.result = "unverifiable"
                status.provenance = "legacy-editable"
                return status
            status.result = "unverifiable" if dep.source else compare_version(status, dep)
        else:
            info = json.loads(raw)
            status.result = (
                compare_source(status, dep, info) if isinstance(info, dict) else "invalid-metadata"
            )
    except (OSError, ValueError, TypeError):
        status.result = "invalid-metadata"
    except subprocess.SubprocessError:
        status.result = "unverifiable"
    if not dep.source and not status.editable and sys.platform == "android":
        from forge_ci.termux_compat import native_tag_mismatch

        if native_tag_mismatch(f"{dep.name} {status.version} is not supported on this platform"):
            status.provenance = "termux-native"
            status.result = compare_version(status, dep)
    return status


def repair_policy(dep: Dependency, status: Status) -> str:
    """Classify repair eligibility using installed provenance and the declared target."""
    if status.result in {"matching", "optional-missing"}:
        return "none"
    if status.result == "invalid-metadata" or status.provenance == "termux-native":
        return "manual"
    if status.editable or status.provenance == "local":
        if dep.source.startswith("file:") and local_path(dep.source).is_dir():
            return "manual"
        return "replace-local"
    return "sync"


def environment_label(context: str = "") -> str:
    """Label the selected interpreter and identify the conventional quality venv."""
    if Path(sys.prefix).name == ".venv-quality":
        return "quality" if context != "runtime" else "quality (selected for runtime)"
    return context or "selected"


def repair_instructions(
    root: Path,
    dep: Dependency,
    status: Status,
    *,
    extras: tuple[str, ...] = (),
    context: str = "",
    remediation: str = "",
) -> str:
    """Show a command that follows the same protection rules as synchronization."""
    policy = repair_policy(dep, status)
    if policy == "manual":
        if status.result == "invalid-metadata":
            return (
                "Repair: use a clean environment or repair the invalid package metadata manually."
            )
        return (
            "Repair: build a wheel from a separate copy and declare that wheel or an exact Git "
            "revision. Building from the declared source directory can change its files."
        )
    options = ["--replace-local"] if policy == "replace-local" else []
    if context:
        options.extend(("--environment", context))
    for extra in extras:
        options.extend(("--extra", extra))
    options.append(dep.name)
    command = f"{remediation or default_command(root)} {shlex.join(options)}"
    if policy == "replace-local":
        return (
            "Protected local/editable installation. To keep it, use a separate runtime environment.\n"
            f"Repair (replace the installed package and preserve the source checkout): {command}"
        )
    return f"Repair: {command}"


def synchronize(
    dep: Dependency,
    status: Status,
    *,
    dry_run: bool,
    replace_local: bool = False,
    root: Path | None = None,
    extras: tuple[str, ...] = (),
    context: str = "",
) -> bool:
    """Install only the selected distribution, then confirm its installed metadata."""
    if status.result == "matching":
        return True
    policy = repair_policy(dep, status)
    if policy == "manual" or (policy == "replace-local" and not replace_local):
        print(
            f"{dep.name}: blocked ({status.result}).\n"
            + repair_instructions(root or Path.cwd(), dep, status, extras=extras, context=context),
            file=sys.stderr,
        )
        return False
    if dry_run:
        action = (
            "replace the local/editable installation with"
            if policy == "replace-local"
            else "install"
        )
        print(f"{dep.name}: would {action} {status.expected}")
        return True
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-deps",
        "--no-input",
        "--disable-pip-version-check",
    ]
    if dep.source or policy == "replace-local":
        command.append("--force-reinstall")
    if dep.source.startswith("file:"):
        command.append("--no-build-isolation")
    try:
        result = subprocess.run(
            [*command, "--", dep.target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        print(f"{dep.name}: could not start pip.", file=sys.stderr)
        return False
    if result.returncode:
        print(
            f"{dep.name}: pip installation failed (exit {result.returncode}).",
            file=sys.stderr,
        )
        return False
    verified = inspect(dep)
    if verified.result != "matching":
        print(
            f"{dep.name}: verification after installation failed ({verified.result}); "
            f"expected {dep.revision or verified.expected}, "
            f"installed {verified.revision or 'unknown provenance'}.",
            file=sys.stderr,
        )
        return False
    print(f"{dep.name}: verified after installation", file=sys.stderr)
    return True


def reconcile_requirements(
    statuses: list[tuple[Dependency, Status]],
    *,
    dry_run: bool,
    json_output: bool = False,
    replace_local: bool = False,
) -> bool:
    """Resolve declared requirements together, preserving exact source pins."""
    targets: list[str] = []
    for dep, status in statuses:
        targets.append(
            f"{dep.name}=={status.version}" if status.provenance == "termux-native" else dep.target
        )
    if not targets:
        return True
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-input",
        "--disable-pip-version-check",
    ]
    if dry_run:
        command.append("--dry-run")
    try:
        result = subprocess.run(
            [*command, "--", *targets],
            check=False,
            stdout=sys.stderr if json_output else None,
        )
    except OSError:
        print("Could not start dependency resolver.", file=sys.stderr)
        return False
    if result.returncode:
        return False
    if dry_run:
        return True
    verified = True
    for dep, previous in statuses:
        status = inspect(dep)
        if (
            (dep.revision or dep.archive_sha256)
            and status.result
            in {
                "revision-mismatch",
                "source-mismatch",
                "unverifiable",
            }
            and (
                repair_policy(dep, status) == "sync"
                or (replace_local and repair_policy(dep, status) == "replace-local")
            )
        ):
            if not synchronize(dep, status, dry_run=False, replace_local=replace_local):
                verified = False
                continue
            status = inspect(dep)
        if status.result != "matching" or (
            previous.provenance == "termux-native"
            and (status.provenance != previous.provenance or status.version != previous.version)
        ):
            print(
                f"{dep.name}: verification after installation failed ({status.result}); "
                f"expected {status.expected}, "
                f"installed {status.revision or status.version or 'unavailable'}.",
                file=sys.stderr,
            )
            verified = False
    return verified


def check(
    root: Path,
    names: tuple[str, ...] = (),
    *,
    remediation: str = "",
    context: str = "runtime",
    extras: tuple[str, ...] = (),
) -> bool:
    """Report dependency failures before importing application modules."""
    try:
        specs = declarations(root, extras)
        selected = (
            [replace(specs[normalize(name)], optional=False) for name in names]
            if names
            else specs.values()
        )
        failures = [
            status
            for dep in selected
            if (status := inspect(dep)).result not in {"matching", "optional-missing"}
        ]
    except (ValueError, KeyError, OSError, ImportError) as error:
        print(
            f"Dependency configuration failed ({error}). Python: {sys.executable}",
            file=sys.stderr,
        )
        return False
    for status in failures:
        actual = status.revision or (
            "missing"
            if status.result == "missing"
            else "unknown provenance"
            if specs[status.name].revision
            else status.version or "unavailable"
        )
        print(
            f"{status.name}: {status.result}; expected {status.expected}, installed {actual}.\n"
            f"Python ({environment_label(context)}): {sys.executable} ({sys.prefix})\n"
            + repair_instructions(
                root,
                specs[status.name],
                status,
                context=context,
                remediation=remediation,
                extras=extras,
            ),
            file=sys.stderr,
        )
    return not failures


def default_command(root: Path) -> str:
    """Construct a shell-quoted remediation command for the current interpreter."""
    if __package__ == "forge_ci":
        return shlex.join(
            [
                sys.executable,
                "-m",
                "forge_ci",
                "--repo",
                str(root),
                "dependencies",
                "sync",
            ]
        )
    return shlex.join(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "sync",
            "--project-root",
            str(root),
        ]
    )


def main(argv: list[str] | None = None, *, root: Path | None = None) -> int:
    """Run dependency check, status or explicit synchronization."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("check", "status", "sync", "installed-requirement", "protect"),
    )
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("names", nargs="*", metavar="DEPENDENCY")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--extra", action="append", default=[])
    selection.add_argument("--no-extras", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--python", type=Path, help="Run with this Python interpreter")
    parser.add_argument("--environment", choices=("runtime", "quality"), default="")
    parser.add_argument(
        "--replace-local",
        action="store_true",
        help="Replace local/editable installations in the selected Python environment",
    )
    args = parser.parse_intermixed_args(argv)
    if args.replace_local and args.action != "sync":
        parser.error("--replace-local requires sync")
    if args.python is not None:
        command = [
            str(args.python.absolute()),
            "-I",
            str(Path(__file__).resolve()),
            args.action,
            *args.names,
        ]
        if args.no_extras:
            command.append("--no-extras")
        for extra in args.extra:
            command.extend(("--extra", extra))
        if args.json:
            command.append("--json")
        if args.dry_run:
            command.append("--dry-run")
        if args.replace_local:
            command.append("--replace-local")
        if args.environment:
            command.extend(("--environment", args.environment))
        try:
            return subprocess.run(command, cwd=args.project_root or root, check=False).returncode
        except OSError:
            parser.error("Could not start the selected Python interpreter")
    if args.action != "sync" and args.dry_run:
        parser.error("Use --dry-run with sync")
    root = args.project_root or root or Path.cwd()
    try:
        if not args.no_extras and args.environment != "runtime":
            args.extra = list(selected_extras(root, args.extra or None))
        specs = declarations(root, tuple(args.extra))
        selected = (
            [specs[name] for name in dict.fromkeys(map(normalize, args.names))]
            if args.names
            else list(specs.values())
        )
    except (ValueError, KeyError, OSError, ImportError) as error:
        if args.json:
            print(json.dumps({"python": sys.executable, "error": str(error)}))
            return 1
        parser.error(str(error))
    if args.action == "check" and args.names:
        selected = [replace(dep, optional=False) for dep in selected]
    statuses = [(dep, inspect(dep)) for dep in selected]
    if args.action == "protect":
        protected = [
            dep.name
            for dep, status in statuses
            if dep.project_requirement
            and (status.editable or status.provenance == "local")
            and (bool(dep.source) or status.result != "matching")
        ]
        for name in protected:
            print(
                f"{name}: project installation could replace a local or editable dependency. "
                "Resolve it explicitly, then use the project's setup procedure.",
                file=sys.stderr,
            )
        return int(bool(protected))
    if args.action == "installed-requirement":
        if not all(
            dep.source
            and status.result == "matching"
            and re.fullmatch(r"[0-9][A-Za-z0-9.!+_-]*", status.version)
            for dep, status in statuses
        ):
            parser.error("Resolve exact dependencies before installing their extras")
        for dep, status in statuses:
            name_with_extras = dep.target.partition("@")[0].strip()
            print(f"{name_with_extras}=={status.version}")
        return 0
    if args.action == "sync":
        print(
            f"Python ({environment_label(args.environment)}): {sys.executable} ({sys.prefix})",
            file=sys.stderr if args.json else sys.stdout,
        )
        protected = [
            dep.name
            for dep, status in statuses
            if repair_policy(dep, status) == "manual"
            or (repair_policy(dep, status) == "replace-local" and not args.replace_local)
            or (status.result == "matching" and (status.editable or status.provenance == "local"))
        ]
        if protected:
            print("Protected dependencies: " + ", ".join(protected), file=sys.stderr)
            for dep, status in statuses:
                if dep.name in protected:
                    print(repair_instructions(root, dep, status), file=sys.stderr)
            if args.json:
                print(json.dumps({"success": False, "protected": protected}))
            return 1
        active = [
            (dep, status)
            for dep, status in statuses
            if status.result != "optional-missing" or args.names
        ]
        if args.dry_run and any(
            repair_policy(dep, status) == "replace-local" for dep, status in active
        ):
            for dep, status in active:
                synchronize(dep, status, dry_run=True, replace_local=args.replace_local)
            resolved = True
        else:
            resolved = reconcile_requirements(
                active,
                dry_run=args.dry_run,
                json_output=args.json,
                replace_local=args.replace_local,
            )
        health: int | None = None
        if resolved and not args.dry_run:
            health = subprocess.run(
                [sys.executable, "-m", "forge_ci.dependencies"],
                check=False,
                stdout=sys.stderr if args.json else None,
            ).returncode
        success = resolved and health in {None, 0}
        if args.json:
            print(
                json.dumps(
                    {
                        "action": "sync",
                        "dry_run": args.dry_run,
                        "resolved": None if args.dry_run else resolved,
                        "plan_succeeded": resolved if args.dry_run else None,
                        "health_exit": health,
                        "success": success,
                        "dependencies": [
                            {
                                "name": dep.name,
                                "before": status.result,
                                "after": None if args.dry_run else inspect(dep).result,
                            }
                            for dep, status in active
                        ],
                    }
                )
            )
        return int(not success)
    failures = [
        status for _, status in statuses if status.result not in {"matching", "optional-missing"}
    ]
    if args.json:
        print(
            json.dumps(
                {
                    "python": sys.executable,
                    "prefix": sys.prefix,
                    "environment": environment_label(args.environment),
                    "dependencies": [
                        {**asdict(status), "repair": repair_policy(dep, status)}
                        for dep, status in statuses
                    ],
                }
            )
        )
    else:
        print(f"Python ({environment_label(args.environment)}): {sys.executable} ({sys.prefix})")
        for _, status in statuses:
            print(
                f"{status.name}: {status.result}; expected {status.expected}; "
                f"installed {status.revision or status.version or 'unavailable'}; "
                f"provenance {status.provenance} {status.source}; location {status.location or 'unavailable'}; "
                f"editable {status.editable}"
            )
        if args.action == "check":
            for dep, status in statuses:
                if status in failures:
                    print(
                        repair_instructions(
                            root,
                            dep,
                            status,
                            extras=tuple(args.extra),
                            context=args.environment,
                        )
                    )
    return int(args.action == "check" and bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
