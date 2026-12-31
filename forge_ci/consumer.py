"""Review canonical consumer files without running checkout code."""

import argparse
import difflib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tomllib
from contextlib import ExitStack
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from forge_ci.agent_policy import reconcile
from forge_ci.consumer_filesystem import replace_checked
from forge_ci.consumer_filesystem import safe_inputs as safe_inputs  # noqa: PLC0414
from forge_ci.consumer_filesystem import write_missing as write_missing  # noqa: PLC0414
from forge_ci.onboarding_templates import consumer_files, render_lock
from forge_ci.policy import POLICY_VERSION, validation_stages
from forge_ci.publish import redact
from forge_ci.registry import valid_repository
from forge_core.ecosystem import compatible, contract, profile
from forge_core.platform import tool_version

# Exact canonical installers from the two pre-merge templates and the prior migration.
PREVIOUS_INSTALLERS = {
    "cbdfc760d59dbb20ab7b66fc72ec8fc4297883d05dda3a2a9174148e5ca16b0f",
    "db15fd63d5a2d77445ca38f9e8ca20317d38bcc5dfd1d8c230f0a1135466fd6f",
    "fd415f27bf1f1b25aa6461cba0172f1b84963504e7ee973fd27cf3b8fe75b282",
}


def _validate_pin(pin: dict[str, Any]) -> None:
    """Require a complete, unambiguous release identity."""
    if set(pin) != {"version", "repository", "manifest"} or not all(
        isinstance(value, str) for value in pin.values()
    ):
        raise ValueError("Incomplete or unsupported consumer lock")
    if (
        not valid_repository(pin["repository"])
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", pin["version"])
        or not re.fullmatch("[0-9a-f]{64}", pin["manifest"])
    ):
        raise ValueError("Invalid distribution, version or manifest pin")


def _verify(pin: dict[str, str], offline: Path | None) -> None:
    """Use the same trusted identity for remote and local release assets."""
    from forge_release.onboarding_release import verify_release

    _validate_pin(pin)
    if offline is None:
        verify_release(pin["repository"], pin["version"], manifest=pin["manifest"])
    else:
        verify_release(pin["repository"], pin["version"], manifest=pin["manifest"], offline=offline)


def upgrade_plan(
    root: Path, args: argparse.Namespace
) -> tuple[bytes, dict[str, str], dict[str, str]]:
    """Check lock transition rules without downloading release assets."""
    from forge_release.cli import version_tuple

    name = "ci/forge.lock"
    safe_inputs(root, name, "forge.toml")
    lock = root / name
    if (root / "forge.toml").exists() or not lock.is_file() or lock.stat().st_mode & 0o111:
        raise ValueError("Upgrade requires an existing non-executable locked consumer pin")
    original = lock.read_bytes()
    old = tomllib.loads(original.decode())
    _validate_pin(old)
    repository = old["repository"]
    if args.distribution is not None and args.distribution != repository:
        raise ValueError("Cannot change the locked distribution")
    target = dict(repository=repository, version=args.version, manifest=args.manifest_sha256)
    _validate_pin(target)
    previous = old["version"]
    if version_tuple(args.version) < version_tuple(previous):
        raise ValueError("Refusing consumer lock downgrade")
    if args.version == previous and old != target:
        raise ValueError("Manifest changed for the same version")
    return original, old, target


def upgrade(
    root: Path, args: argparse.Namespace, *, transaction: ExitStack | None = None
) -> dict[str, str]:
    """Verify an explicit release before changing only the existing lock."""
    name = "ci/forge.lock"
    lock = root / name
    original, old, target = upgrade_plan(root, args)
    repository, previous = old["repository"], old["version"]
    _verify(target, args.offline)
    safe_inputs(root, name, "forge.toml")
    if (
        (root / "forge.toml").exists()
        or lock.read_bytes() != original
        or lock.stat().st_mode & 0o111
    ):
        raise ValueError("Consumer lock changed during verification; retry")
    if old == target:
        return {name: "verified"}
    backup = f"{name}.{previous}.bak"
    safe_inputs(root, backup)
    if args.dry_run:
        return {name: f"preview {repository} {previous} -> {args.version} ({args.manifest_sha256})"}
    with ExitStack() as rollback:
        with (root / backup).open("xb") as stream:
            rollback.callback((root / backup).unlink, missing_ok=True)
            stream.write(original)
        rendered = render_lock(repository, args.version, args.manifest_sha256)
        replace_checked(lock, original, rendered)
        if transaction is not None:
            rollback.callback(replace_checked, lock, rendered.encode(), original.decode())
            transaction.callback(rollback.pop_all().close)
        rollback.pop_all()
    return {name: "updated", backup: "recovery copy"}


def review(root: Path, args: argparse.Namespace) -> dict[str, str]:
    """Only create absent managed files, preserving all existing customizations."""
    safe_inputs(root, "ci/forge.lock", "forge-ci.toml")
    config = root / "forge-ci.toml"
    settings = tomllib.loads(config.read_text()) if config.exists() else {}
    lock = root / "ci/forge.lock"
    original = lock.read_bytes() if lock.exists() else None
    pin = tomllib.loads(original.decode()) if original is not None else {}
    version = pin.get("version", args.version)
    repository = pin.get("repository", args.distribution)
    manifest = pin.get("manifest", args.manifest_sha256)
    if not all(item is None or isinstance(item, str) for item in (version, repository, manifest)):
        raise ValueError("Invalid consumer lock types")
    pinned = bool(version and repository and manifest)
    if pinned and (not valid_repository(repository) or not re.fullmatch("[0-9a-f]{64}", manifest)):
        raise ValueError("Invalid distribution or manifest pin")
    if lock.exists() and any(
        value is not None and pin.get(key) != value
        for key, value in (
            ("version", args.version),
            ("repository", args.distribution),
            ("manifest", args.manifest_sha256),
        )
    ):
        raise ValueError("Lock differs from supplied trusted pins")
    if lock.exists() and not pinned:
        raise ValueError("Incomplete lock")
    if lock.exists():
        _validate_pin(pin)

    if args.action in {"verify", "certify"} and original is None:
        raise ValueError("Verification requires a complete existing lock")
    if args.action == "certify":
        check_policy(settings)
        _validate_setup(root, settings)
        if settings["language"] in ("python", "mixed"):
            validation_stages(
                settings.get("quality", {}),
                strict=True,
                application=settings.get("profile") == "application",
            )

    language = settings.get("language", "python")
    files = consumer_files(
        "src",
        "interfaces",
        repository or "standalone/platform",
        version or "0.0.0",
        language=language,
        native_root="src",
        manifest=manifest or "",
    )
    files.pop("Doxyfile", None)
    files.pop("AGENTS.md", None)
    diff = args.action == "diff"
    changes = compare(root, files, shared=False, apply=False, diff=diff, pinned=pinned)
    agents = reconcile(root, diff=diff)
    installer = "scripts/install_forge_ci.sh"
    if (
        args.action == "sync"
        and original is not None
        and not agents
        and set(changes) == {installer}
        and (root / installer).is_file()
        and stat.S_IMODE((root / installer).stat().st_mode) == 0o755
    ):
        old = (root / installer).read_bytes()
        if hashlib.sha256(old).hexdigest() in PREVIOUS_INSTALLERS:
            if args.dry_run:
                changes[installer] = "would update canonical installer"
            else:
                safe_inputs(root, installer, "ci/forge.lock")
                if lock.read_bytes() != original:
                    raise ValueError("Consumer lock changed during migration")
                replace_checked(root / installer, old, files[installer])
                changes[installer] = "updated"
    if (
        args.action == "sync"
        and not args.dry_run
        and pinned
        and config.exists()
        and all(value == "missing" for value in changes.values())
    ):
        with ExitStack() as rollback:
            write_missing(root, files, changes, rollback)
            agents = reconcile(root, apply=True)
            rollback.pop_all()
    changes.update(agents)
    if args.action in {"verify", "certify"}:
        _verify(pin, args.offline)
        safe_inputs(root, "ci/forge.lock")
        if lock.read_bytes() != original:
            raise ValueError("Lock changed during verification")
    if args.action == "inventory":
        changes.update({"pin." + key: value for key, value in pin.items()})
    return changes


def main(root: Path, arguments: list[str]) -> int:
    """Audit a checkout or registered local siblings and report drift."""
    parser = argparse.ArgumentParser(prog="forge-ci consumer")
    parser.add_argument(
        "action",
        choices=["audit", "inventory", "status", "diff", "verify", "sync", "upgrade", "certify"],
        help="certify checks local configuration, managed files and pinned release integrity only",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--locked", action="store_true")
    modes.add_argument(
        "--shared", action="store_true", help="Preview or sync the shared platform contract"
    )
    modes.add_argument("--agents-only", action="store_true")
    parser.add_argument("--ecosystem", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--version")
    parser.add_argument("--distribution")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--offline", type=Path, help="Local directory of pinned release assets")
    args = parser.parse_args(arguments)
    if args.action == "upgrade" and not (args.locked and args.version and args.manifest_sha256):
        parser.error("upgrade requires --locked --version VERSION --manifest-sha256 DIGEST")
    if args.offline and args.action not in {"verify", "certify", "upgrade"}:
        parser.error("--offline requires verify, certify or upgrade")
    if args.ecosystem and args.action not in {"audit", "inventory", "status", "diff"}:
        parser.error("--ecosystem requires a read-only inspection command")
    if args.agents_only and args.action in {"verify", "certify"}:
        parser.error("Agent policy alone cannot verify a release")
    roots = [root]
    if args.ecosystem:
        try:
            safe_inputs(root, "repositories.toml")
            registry = tomllib.loads((root / "repositories.toml").read_text())
            if not isinstance(registry.get("repositories"), dict):
                raise TypeError("Missing repositories table")
        except (OSError, ValueError, TypeError) as error:
            parser.error(redact(str(error)))
        roots = [
            root.parent / name
            for name in registry["repositories"]
            if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name)
        ]
    report: dict[str, dict[str, str]] = {}
    for checkout in roots:
        try:
            if checkout.is_symlink() or not checkout.is_dir():
                raise ValueError("Local checkout unavailable")
            if (args.offline or args.action == "certify") and (
                args.shared or (checkout / "forge.toml").exists()
            ):
                raise ValueError("This action requires a locked consumer")
            if args.action == "upgrade":
                changes = upgrade(checkout, args)
            elif args.agents_only:
                changes = reconcile(
                    checkout,
                    apply=args.action == "sync" and not args.dry_run,
                    diff=args.action == "diff",
                )
            elif args.shared or (not args.locked and (checkout / "forge.toml").exists()):
                if any(
                    value is not None
                    for value in (args.version, args.distribution, args.manifest_sha256)
                ):
                    raise ValueError("Shared mode cannot consume legacy lock arguments")
                changes = migrate(
                    checkout,
                    apply=args.action == "sync" and not args.dry_run,
                    diff=args.action == "diff",
                )
            else:
                changes = review(checkout, args)
            report[checkout.name] = {name: redact(value) for name, value in changes.items()}
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            subprocess.SubprocessError,
        ) as exc:
            report[checkout.name] = {"error": redact(str(exc))}
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for repo, changes in report.items():
            print(repo, "OK" if not changes else "")
            for path, detail in changes.items():
                print(f"  {path}  {detail}")
    if args.action == "upgrade":
        return int(any("error" in row for row in report.values()))
    return int(
        any(
            value not in {"created", "updated", "would update canonical installer"}
            for row in report.values()
            for key, value in row.items()
            if not key.startswith("pin.")
        )
    )


def parse_setup(arguments: list[str]) -> None:
    """Validate setup options before reading any checkout files."""
    parser = argparse.ArgumentParser(
        prog="forge-ci consumer-setup",
        description="Provision dependencies and run setup hooks declared in forge-ci.toml.",
        allow_abbrev=False,
    )
    parser.parse_args(arguments)


def setup_command(root: Path, arguments: list[str]) -> int:
    """Report setup failures without exposing arbitrary hook arguments."""
    parse_setup(arguments)
    try:
        return setup(root)
    except subprocess.CalledProcessError as exc:
        message = (
            f"setup command exited {exc.returncode}. Review the provisioner or setup hook output"
        )
    except subprocess.SubprocessError:
        message = "setup subprocess failed. Check the project interpreter and hook output"
    except OSError as exc:
        message = (
            f"{exc.filename or root}: {exc.strerror or exc}. Check forge-ci.toml, "
            "the quality environment and setup executables"
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        message = f"check forge-ci.toml and pyproject.toml: {exc}"
    print(redact(f"consumer-setup ({root}): {message}"), file=sys.stderr)
    return 1


def _setup_config(root: Path) -> dict[str, Any]:
    safe_inputs(root, "forge-ci.toml", "pyproject.toml")
    return tomllib.loads((root / "forge-ci.toml").read_text())


def _validate_setup(root: Path, config: dict[str, Any]) -> None:
    if "schema_version" in config:
        from forge_ci.consumer_policy import preflight_policy

        preflight_policy(root, config)
    else:
        validate_settings(root, config)


def setup(root: Path) -> int:
    """Provision configured extras and project-specific prerequisites."""
    config = _setup_config(root)
    _validate_setup(root, config)
    _provision(root, config)
    return 0


def _provision(root: Path, config: dict[str, Any]) -> None:
    """Run the same validated consumer policy on local and hosted interpreters."""
    from forge_ci.revisions import selected_extras

    consumer = config.get("consumer", {})
    python_project = config["language"] in ("python", "mixed")
    standard = (
        python_project and config.get("profile") != "application" and "provision" not in consumer
    )
    commands = hooks(consumer, "setup")
    python = os.environ.get("FORGE_PROJECT_PYTHON", str(root / ".venv-quality/bin/python"))
    cli = [python, "-I", "-m", "forge_ci"]
    extras = selected_extras(root, config=config) if python_project else ()
    selection = [arg for extra in extras for arg in ("--extra", extra)] or ["--no-extras"]

    if standard:
        subprocess.run([*cli, "setup", *selection], cwd=root, check=True)
    elif python_project:
        subprocess.run([*cli, "setup-tools"], cwd=root, check=True)
    if "provision" in consumer:
        from forge_ci.provision import configured_setup

        configured_setup(
            root,
            consumer["provision"],
            extras=extras,
            doxygen=config.get("documentation", {}).get("doxygen_generate", False),
        )
    for command in commands:
        subprocess.run(command, cwd=root, check=True)
    # Hooks and custom installers can change the environment after setup.
    if not python_project or commands or "provision" in consumer:
        subprocess.run([*cli, "setup-tools"], cwd=root, check=True)
    if python_project and (not standard or commands):
        subprocess.run(
            [
                python,
                "-I",
                "-m",
                "forge_ci.environment_health",
                "--record",
                "--project",
                *selection,
            ],
            cwd=root,
            check=True,
        )
    if config["language"] == "mixed":
        subprocess.run([*cli, "doctor"], cwd=root, check=True)


def hosted_setup(root: Path, registry: Path, repository: str) -> tuple[str, ...] | None:
    """Apply trusted registry selections and return extras for independent verification."""
    from forge_ci.registry import quality_extras, quality_setup, repository_entry
    from forge_ci.revisions import selected_extras

    config = _setup_config(root)
    custom = quality_setup(registry, repository) != "standard"
    if config.get("language") in {"c", "cpp"}:
        if not custom:
            _validate_setup(root, config)
            _provision(root, config)
        return None
    if config.get("language") not in {"python", "mixed"}:
        raise ValueError("Invalid consumer language")
    requested = quality_extras(registry, repository).split(",")
    consumer = config.setdefault("consumer", {})
    selected = list(selected_extras(root, config=config))
    explicit = "quality_extras" in repository_entry(registry, repository)
    if custom or explicit or "extras" not in consumer:
        manifest = tomllib.loads((root / "pyproject.toml").read_text())
        declared = manifest.get("project", {}).get("optional-dependencies", {})
        if not isinstance(declared, dict):
            raise ValueError("Invalid optional-dependencies declaration")
        for extra in filter(None, requested):
            if extra in declared:
                selected.append(extra)
            elif custom:
                print(f"Custom setup: extra not declared: {extra}", file=sys.stderr)
            elif explicit:
                raise ValueError(f"Unknown registry extra: {extra}")
    consumer["extras"] = selected
    extras = selected_extras(root, config=config)
    # Older pinned bootstraps may not yet install policy-selected pytest plugins.
    from forge_ci.provision import tool_requirements
    from forge_ci.revisions import declarations
    from forge_ci.verify_tools import missing_requirements

    if custom:
        declarations(root, extras)
    else:
        _validate_setup(root, config)
    testing = config.get("testing", {})
    if not isinstance(testing, dict):
        raise ValueError("Invalid testing configuration")
    pins = tool_requirements(testing, build=False)
    if missing := missing_requirements(pins):
        subprocess.run(
            [sys.executable, "-I", "-m", "forge_ci.provision", "--install-only", "--", *missing],
            cwd=root,
            check=True,
        )
    if not custom:
        _provision(root, config)
    if missing_requirements(pins):
        raise ValueError("Hosted setup did not satisfy testing requirements")
    return extras


def hooks(settings: dict[str, object], phase: str) -> list[list[str]]:
    """Accept explicit argument vectors only, without shell interpolation."""
    if not isinstance(settings, dict) or settings.keys() - {
        "extras",
        "setup",
        "validate",
        "provision",
    }:
        raise ValueError("Invalid consumer settings")
    commands = settings.get(phase, [])
    if not isinstance(commands, list) or any(
        not isinstance(argv, list) or not argv or any(not isinstance(arg, str) for arg in argv)
        for argv in commands
    ):
        raise ValueError(f"Invalid consumer {phase} hooks")
    return commands


def shared_files(root: Path) -> dict[str, str]:
    """Reuse legacy project configuration with platform-neutral launchers."""
    from forge_ci.consumer_policy import policy_plan

    config = root / "forge-ci.toml"

    source = "src" if (root / "src").is_dir() else "."
    planned = {}
    if config.is_file():
        settings = tomllib.loads(config.read_text())
        language = settings.get("language", "python")
        if (
            language in {"python", "mixed"}
            and not (root / "pyproject.toml").exists()
            and not (root / "ci/forge.lock").exists()
        ):
            _, _, auxiliary = policy_plan(root, update=True)
            planned = {
                path.relative_to(root).as_posix(): value for path, value in auxiliary.items()
            }
    else:
        _, content, auxiliary = policy_plan(root, fallback_language="python")
        language = tomllib.loads(content)["language"]
        planned = {path.relative_to(root).as_posix(): value for path, value in auxiliary.items()}
        planned["forge-ci.toml"] = content
    files = consumer_files(
        source, "interfaces", shared=True, language=language, native_root=source, quality_extras=[]
    )
    files.update(planned)
    return files


def migrate(
    root: Path,
    *,
    apply: bool = False,
    diff: bool = False,
    policy: dict[str, Any] | None = None,
    transaction: ExitStack | None = None,
) -> dict[str, str]:
    """Only add missing files. Divergent wrappers require deliberate migration."""
    safe_inputs(root, "forge-ci.toml", "forge.toml", "CMakeLists.txt", "pyproject.toml")
    files = shared_files(root)
    files.pop("AGENTS.md", None)
    changes = compare(root, files, shared=True, apply=False, diff=diff, policy=policy)
    agents = reconcile(root, diff=diff)
    if apply and not diff and all(value == "missing" for value in changes.values()):
        with ExitStack() as rollback:
            write_missing(root, files, changes, rollback)
            instructions = root / "AGENTS.md"
            before = instructions.read_bytes() if instructions.exists() else None
            agents = reconcile(root, apply=True)
            if transaction is not None:
                if agents and before is None:
                    rollback.callback(instructions.unlink, missing_ok=True)
                elif agents and before is not None:
                    from forge_ci.agent_policy import proposed

                    after = proposed(before.decode()).encode()
                    rollback.callback(replace_checked, instructions, after, before.decode())
                transaction.callback(rollback.pop_all().close)
            rollback.pop_all()
    elif (
        transaction is None
        and apply
        and not diff
        and agents == {"AGENTS.md": "missing"}
        and (root / "ci/forge.lock").is_file()
    ):
        # The independent managed instructions can be adopted in a locked checkout.
        agents = reconcile(root, apply=True)
    changes.update(agents)
    return changes


def validate_settings(root: Path, config: dict[str, Any]) -> list[str]:
    """Share setup prerequisites with the offline audit."""
    if config.get("language") not in ("python", "mixed", "cpp", "c"):
        raise ValueError("Invalid consumer schema or language")
    if config.get("profile", "library") not in ("library", "application"):
        raise ValueError("Invalid consumer profile")
    for phase in ("setup", "validate"):
        hooks(config.get("consumer", {}), phase)
    consumer = config.get("consumer", {})
    if "provision" in consumer:
        from forge_ci.provision import configured_arguments

        configured_arguments(consumer["provision"], termux=False)
    from forge_core.qualification import normalize_extras

    extras = list(normalize_extras(consumer.get("extras", [])))
    if config["language"] in ("python", "mixed"):
        manifest = root / "pyproject.toml"
        if manifest.is_file():
            available = (
                tomllib.loads(manifest.read_text())
                .get("project", {})
                .get("optional-dependencies", {})
            )
            if set(extras) - available.keys():
                raise ValueError(
                    "Unknown consumer extras: " + ", ".join(sorted(set(extras) - available.keys()))
                )
            if available and "extras" not in consumer and config.get("profile") != "application":
                raise ValueError(
                    "Select [consumer] extras explicitly in forge-ci.toml "
                    "(use [] for base dependencies only). Available: "
                    + ", ".join(sorted(available))
                )
    return extras


def canonical_manifest(files: dict[str, str], shared: bool) -> dict[str, Any]:
    """Derive the inventory exclusively from the trusted release renderer."""
    return {
        "schema": 1,
        "release": tool_version(),
        "mode": "shared" if shared else "locked",
        "files": {
            name: {
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "mode": 0o755 if name.startswith(("ci/", "scripts/")) else 0o644,
            }
            for name, text in files.items()
            if name
            not in {
                "AGENTS.md",
                "forge.toml",
                "forge-ci.toml",
                "forge-ci-exceptions.toml",
                "Doxyfile",
                "pyproject.toml",
                ".clang-format",
                "ci/forge.lock",
            }
        },
        "optional": ["ci/dev_check.sh", "ci/open_pr.sh", "ci/setup_quality_env.sh"]
        if shared
        else [],
        "retired": [
            "ci/forge.lock",
            "scripts/install_forge_ci.sh",
            "scripts/install_quality_doxygen.sh",
            "ci/install_quality_doxygen.sh",
        ]
        if shared
        else ["forge.toml"],
    }


def exceptions(root: Path, policy: dict[str, Any]) -> dict[str, str]:
    """Only trusted profile maintainers can exempt an exact alias revision."""
    allowed = {}
    for entry in policy.get("repositories", {}).get(root.name, {}).get("consumer_exceptions", []):
        name = entry["path"]
        if (
            name not in {"ci/dev_check.sh", "ci/open_pr.sh", "ci/setup_quality_env.sh"}
            or name in allowed
            or not entry["owner"].strip()
            or not entry["reason"].strip()
            or entry["release"] != tool_version()
            or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])
            or date.fromisoformat(str(entry["expires"])) < datetime.now(UTC).date()
        ):
            raise ValueError(f"Invalid or expired consumer exception for {name}")
        allowed[name] = entry["sha256"]
    return allowed


def compare(
    root: Path,
    files: dict[str, str],
    *,
    shared: bool,
    apply: bool,
    diff: bool,
    pinned: bool = True,
    policy: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Inspect managed bytes and project policy without executing checkout code."""
    manifest = canonical_manifest(files, shared)
    if shared:
        packaged = json.loads(Path(__file__).with_name("consumer-manifest.json").read_bytes())
        if packaged != manifest:
            raise ValueError("Shared manifest does not match the executing release and templates")
    if policy is None:
        policy = profile() if shared else {}
    allowed = exceptions(root, policy) if shared else {}
    changes: dict[str, str] = {}
    safe_inputs(root, *files, *manifest["retired"], "pyproject.toml")
    for name in manifest["retired"]:
        if (root / name).exists():
            changes[name] = "retired path, preserved"
    for name, text in files.items():
        path = root / name
        expected = manifest["files"].get(name)
        if name == "ci/forge.lock" and not pinned:
            changes[name] = "requires version, distribution and trusted manifest SHA256"
            continue
        if not shared and name == "forge-ci.toml" and not path.exists():
            changes[name] = "onboard first with explicit project settings"
            continue
        if path.exists():
            if name == "ci/forge.lock" and stat.S_IMODE(path.stat().st_mode) & 0o111:
                changes[name] = "lock must not be executable"
            if not expected:
                try:
                    if name == "forge.toml":
                        if not compatible(manifest["release"], contract(root, policy)):
                            changes[name] = "incompatible platform release"
                    elif name == "forge-ci.toml":
                        settings = tomllib.loads(path.read_text())
                        validate_settings(root, settings)
                        check_policy(settings)
                    elif name.endswith(".toml"):
                        tomllib.loads(path.read_text())
                except (ValueError, TypeError, KeyError, AttributeError) as error:
                    changes[name] = f"invalid configuration: {error}"
                continue
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            mode = stat.S_IMODE(path.stat().st_mode)
            if mode != expected["mode"]:
                changes[name] = f"mode {mode:04o}, expected {expected['mode']:04o}"
            if actual in (expected["sha256"], allowed.get(name)):
                continue
            changes[name] = (
                changes.get(name, "")
                + f" divergent, preserved ({manifest['release']} expected {expected['sha256']}, got {actual})"
            )
        else:
            if name in manifest["optional"]:
                continue
            changes[name] = "missing"
        if diff:
            before = path.read_bytes().decode(errors="replace") if path.exists() else ""
            changes[name] += "\n" + "".join(
                difflib.unified_diff(
                    before.splitlines(True), text.splitlines(True), name, name + ".proposed"
                )
            )
    if apply and not diff and all(value == "missing" for value in changes.values()):
        with ExitStack() as rollback:
            write_missing(root, files, changes, rollback)
            rollback.pop_all()
    return changes


def check_policy(settings: dict[str, Any]) -> None:
    """Allow project-owned extensions without accepting weaker mandatory stages."""
    if type(settings.get("schema_version")) is not int or settings["schema_version"] != 1:
        raise ValueError("Invalid schema")
    version = settings.get("policy_version", 0)
    if type(version) is not int or version not in (0, POLICY_VERSION):
        raise ValueError("Unknown policy version")
    from forge_ci_engine.source_scope import scope_settings

    scope_settings(settings.get("scope", {}))
    quality = settings.get("quality", {})
    if not isinstance(quality, dict):
        raise TypeError("Invalid quality policy")
    if settings["language"] in ("python", "mixed"):
        validation_stages(
            quality,
            strict=version == POLICY_VERSION,
            application=settings.get("profile") == "application",
        )


def python_validation_hooks(
    root: Path, architecture: list[list[str]], validation_hooks: list[list[str]]
) -> list[list[str]]:
    """Run each custom Python command once using the selected quality interpreter."""
    additional: list[list[str]] = []
    # Keep consumer hooks after the built-in stages. Compare only custom checks.
    registered = architecture.copy()
    for hook in validation_hooks:
        argv = hook[1:] if hook[0] in {"python", "python3", sys.executable} else hook
        if argv and argv[0].endswith(".py") and (root / argv[0]).is_file():
            hook = [sys.executable, str((root / argv[0]).resolve()), *argv[1:]]
        if hook not in registered:
            registered.append(hook)
            additional.append(hook)
    return additional
