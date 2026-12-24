"""Consumer command dispatch and locked-release migration."""

import argparse
import hashlib
import json
import re
import stat
import subprocess
import tempfile
import tomllib
from pathlib import Path

from forge_ci.agent_policy import reconcile
from forge_ci.consumer import compare, migrate, safe_inputs
from forge_ci.onboarding_templates import consumer_files
from forge_ci.policy import validation_stages
from forge_ci.publish import redact
from forge_ci.registry import valid_repository

PREVIOUS_INSTALLER = "db15fd63d5a2d77445ca38f9e8ca20317d38bcc5dfd1d8c230f0a1135466fd6f"


def atomic_replace(root: Path, name: str, original: bytes, expected: str) -> None:
    """Replace a verified managed file only if its bytes are unchanged."""
    path = root / name
    safe_inputs(root, name)
    mode = stat.S_IMODE(path.stat().st_mode)
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        candidate = Path(staging) / path.name
        candidate.write_text(expected)
        candidate.chmod(mode)
        safe_inputs(root, name)
        if path.read_bytes() != original or stat.S_IMODE(path.stat().st_mode) != mode:
            raise ValueError(f"{name} changed during verification")
        candidate.replace(path)


def review(root: Path, args: argparse.Namespace) -> dict[str, str]:
    """Only create absent managed files, preserving all existing customizations."""
    safe_inputs(root, "ci/forge.lock", "forge-ci.toml")
    config = root / "forge-ci.toml"
    settings = tomllib.loads(config.read_text()) if config.exists() else {}
    lock = root / "ci/forge.lock"
    original = lock.read_bytes() if lock.exists() else None
    pin = tomllib.loads(original.decode()) if original is not None else {}
    upgrading = args.action == "upgrade"
    if upgrading:
        if original is None or not args.version or not args.manifest_sha256:
            raise ValueError("Upgrade requires existing lock, --version and --manifest-sha256")
        if set(pin) != {"version", "repository", "manifest"} or not all(
            isinstance(value, str) and value for value in pin.values()
        ):
            raise ValueError("Invalid existing lock")
        if not valid_repository(pin["repository"]) or not re.fullmatch(
            "[0-9a-f]{64}", pin["manifest"]
        ):
            raise ValueError("Invalid existing lock")
        pin.update(version=args.version, manifest=args.manifest_sha256)
        if args.distribution:
            pin["repository"] = args.distribution
    version = pin.get("version", args.version)
    repository = pin.get("repository", args.distribution)
    manifest = pin.get("manifest", args.manifest_sha256)
    if not all(item is None or isinstance(item, str) for item in (version, repository, manifest)):
        raise ValueError("Invalid consumer lock types")
    pinned = bool(version and repository and manifest)
    if pinned and (
        not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        or not valid_repository(repository)
        or not re.fullmatch("[0-9a-f]{64}", manifest)
    ):
        raise ValueError("Invalid distribution or manifest pin")
    if (
        not upgrading
        and lock.exists()
        and any(
            value is not None and pin.get(key) != value
            for key, value in (
                ("version", args.version),
                ("repository", args.distribution),
                ("manifest", args.manifest_sha256),
            )
        )
    ):
        raise ValueError("Lock differs from supplied trusted pins")
    if lock.exists() and not pinned:
        raise ValueError("Incomplete lock")
    if lock.exists() and set(pin) != {"version", "repository", "manifest"}:
        raise ValueError("Incomplete or unsupported consumer lock")

    if args.action in {"verify", "certify", "upgrade"} and (not pinned or original is None):
        raise ValueError("Verification requires a complete existing lock")
    if args.action == "certify":
        from forge_ci.language import repository_language

        language = repository_language(root)
        if language in {"python", "mixed"}:
            validation_stages(
                settings.get("quality", {}),
                strict=True,
                application=settings.get("profile") == "application",
            )
        if language != "python" and not isinstance(settings.get("native"), dict):
            raise ValueError("Missing native configuration")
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
    installer = "scripts/install_forge_ci.sh"
    safe_inputs(root, installer)
    old = (root / installer).read_bytes() if (root / installer).exists() else None
    migrate_installer = (
        args.action == "sync"
        and pinned
        and config.exists()
        and old is not None
        and hashlib.sha256(old).hexdigest() == PREVIOUS_INSTALLER
        and stat.S_IMODE((root / installer).stat().st_mode) == 0o755
    )
    changes = compare(
        root,
        files,
        shared=False,
        apply=args.action == "sync"
        and not args.dry_run
        and pinned
        and config.exists()
        and not migrate_installer,
        diff=args.action == "diff",
        pinned=pinned,
    )
    changes.update(
        reconcile(
            root,
            apply=args.action == "sync" and not args.dry_run and pinned and config.exists(),
            diff=args.action == "diff",
        )
    )
    if migrate_installer and old is not None and set(changes) == {installer}:
        if args.dry_run:
            changes[installer] = "would update canonical installer"
        else:
            atomic_replace(root, installer, old, files[installer])
            changes[installer] = "updated"
    if args.action in {"verify", "certify", "upgrade"}:
        from forge_release.onboarding_release import verify_checksums, verify_release

        if args.offline:
            safe_inputs(
                args.offline,
                "SHA256SUMS",
                "bootstrap_quality.sh",
                f"forge_ci-{version}-py3-none-any.whl",
            )
            if hashlib.sha256((args.offline / "SHA256SUMS").read_bytes()).hexdigest() != manifest:
                raise ValueError("Untrusted offline manifest")
            verify_checksums(args.offline, version)
        else:
            verify_release(repository, version, manifest=manifest)
        if upgrading and not changes and original is not None:
            if args.dry_run:
                changes["ci/forge.lock"] = f"would upgrade to {version}"
            else:
                atomic_replace(root, "ci/forge.lock", original, files["ci/forge.lock"])
                changes["ci/forge.lock"] = "updated"
    return changes


def main(root: Path, arguments: list[str]) -> int:
    """Audit a checkout or registered local siblings and report drift."""
    parser = argparse.ArgumentParser(prog="forge-ci consumer")
    parser.add_argument(
        "action",
        choices=["audit", "inventory", "status", "diff", "verify", "sync", "upgrade", "certify"],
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
    parser.add_argument("--offline", type=Path, help="Directory containing trusted release assets")
    args = parser.parse_args(arguments)
    if args.ecosystem and args.action in {"sync", "upgrade"}:
        parser.error("--ecosystem requires a read-only action")
    if args.offline and args.action not in {"verify", "certify", "upgrade"}:
        parser.error("--offline requires verify, certify or upgrade")
    roots = [root]
    if args.ecosystem:
        try:
            safe_inputs(root, "repositories.toml")
            registry = tomllib.loads((root / "repositories.toml").read_text())
            if not isinstance(registry.get("repositories"), dict):
                raise TypeError("Missing repositories table")
        except (OSError, ValueError, TypeError) as error:
            parser.error(str(error))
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
            locked = not args.agents_only and not (
                args.shared or (not args.locked and (checkout / "forge.toml").exists())
            )
            if not locked and (args.action in {"upgrade", "certify"} or args.offline):
                raise ValueError("This action requires a locked consumer")
            if args.agents_only:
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
                if args.action == "inventory":
                    lock = checkout / "ci/forge.lock"
                    if lock.exists():
                        changes.update(
                            {
                                "pin." + key: value
                                for key, value in tomllib.loads(lock.read_text()).items()
                            }
                        )
            report[checkout.name] = changes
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
    return int(
        any(
            value not in {"created", "updated"}
            and not (args.dry_run and value.startswith("would "))
            for row in report.values()
            for key, value in row.items()
            if not key.startswith("pin.")
        )
    )
