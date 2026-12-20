"""Review canonical consumer files without running checkout code."""

import argparse
import difflib
import hashlib
import json
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

from forge_ci.onboarding_templates import consumer_files
from forge_ci.publish import redact
from forge_ci.registry import valid_repository

# Byte identity of the canonical installer in release/0.12.1.
PREVIOUS_INSTALLER = "db15fd63d5a2d77445ca38f9e8ca20317d38bcc5dfd1d8c230f0a1135466fd6f"


def review(root: Path, args: argparse.Namespace) -> dict[str, str]:
    """Preserve customizations while migrating recognized managed files."""
    for name in (
        "ci",
        "scripts",
        ".github",
        ".github/workflows",
        "ci/forge.lock",
        "forge-ci.toml",
        "forge-ci-exceptions.toml",
    ):
        if (root / name).is_symlink():
            raise ValueError(f"Unsafe path {name}")
    config = root / "forge-ci.toml"
    settings = tomllib.loads(config.read_text()) if config.exists() else {}
    lock = root / "ci/forge.lock"
    original = lock.read_bytes() if lock.is_file() else None
    pin = tomllib.loads(original.decode()) if original is not None else {}
    upgrading = args.action == "upgrade"
    if upgrading:
        if not pin or not args.version or not args.manifest_sha256:
            raise ValueError("Upgrade requires existing lock, --version and --manifest-sha256")
        if set(pin) != {"version", "repository", "manifest"}:
            raise ValueError("Invalid existing lock")
        pin.update(version=args.version, manifest=args.manifest_sha256)
        if args.distribution:
            pin["repository"] = args.distribution
    version = pin.get("version", args.version)
    repository = pin.get("repository", args.distribution)
    manifest = pin.get("manifest", args.manifest_sha256)
    if not all(isinstance(item, str) for item in (version or "", repository or "", manifest or "")):
        raise ValueError("Invalid consumer lock types")
    pinned = bool(version and repository and manifest)
    if pinned and (not valid_repository(repository) or not re.fullmatch("[0-9a-f]{64}", manifest)):
        raise ValueError("Invalid distribution or manifest pin")
    if lock.exists() and set(pin) != {"version", "repository", "manifest"}:
        raise ValueError("Incomplete or unsupported consumer lock")
    if args.action == "certify":
        from forge_ci.language import repository_language
        from forge_ci.policy import missing_stages

        language = repository_language(root)
        if language in {"python", "mixed"}:
            stages = settings.get("quality", {}).get("stages")
            if stages is not None and (
                not isinstance(stages, list)
                or missing_stages(stages, application=settings.get("profile") == "application")
            ):
                raise ValueError("Missing mandatory quality stages")
        if language != "python" and not isinstance(settings.get("native"), dict):
            raise ValueError("Missing native configuration")
    if config.exists():
        hooks(settings.get("consumer", {}), "validate")
        hooks(settings.get("consumer", {}), "setup")
    language = settings.get("language", "python")
    files = consumer_files(
        "src",
        "interfaces",
        repository or "markisrt4/ForgeMetalWare",
        version or "0.0.0",
        language=language,
        native_root="src",
        manifest=manifest or "",
    )
    files.pop("Doxyfile", None)
    changes = {}
    for name, expected in files.items():
        path = root / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            changes[name] = "unsafe"
            continue
        if name == "ci/forge.lock" and not pinned:
            changes[name] = "requires version, distribution and trusted manifest SHA256"
            continue
        if name in ("forge-ci.toml", "forge-ci-exceptions.toml", "ci/forge.lock") and path.exists():
            tomllib.loads(path.read_text())
            if name == "forge-ci.toml" and settings.get("schema_version") != 1:
                changes[name] = "invalid schema"
            continue
        if name == "forge-ci.toml" and not path.exists():
            changes[name] = "onboard first with explicit project settings"
            continue
        if path.exists() and path.read_bytes() == expected.encode():
            if name.startswith(("ci/", "scripts/")) and not path.stat().st_mode & 0o111:
                changes[name] = "missing executable bit"
            continue
        if args.action == "diff":
            before = redact(path.read_text()) if path.exists() else ""
            changes[name] = "".join(
                difflib.unified_diff(
                    before.splitlines(True),
                    redact(expected).splitlines(True),
                    name,
                    name + ".proposed",
                )
            )
        elif (
            args.action == "sync"
            and name == "scripts/install_forge_ci.sh"
            and path.is_file()
            and pinned
            and config.exists()
            and hashlib.sha256(path.read_bytes()).hexdigest() == PREVIOUS_INSTALLER
        ):
            if args.dry_run:
                changes[name] = "would update canonical installer"
            else:
                with tempfile.TemporaryDirectory(dir=path.parent) as staging:
                    candidate = Path(staging) / path.name
                    candidate.write_text(expected)
                    candidate.chmod(0o755)
                    if (
                        path.is_symlink()
                        or hashlib.sha256(path.read_bytes()).hexdigest() != PREVIOUS_INSTALLER
                    ):
                        raise ValueError("Installer changed during sync")
                    candidate.replace(path)
                changes[name] = "updated"
        elif path.exists():
            changes[name] = "divergent, preserved"
        elif args.action == "sync" and not args.dry_run and pinned and config.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x") as stream:
                stream.write(expected)
            if name.startswith(("ci/", "scripts/")) and name != "ci/forge.lock":
                path.chmod(0o755)
            changes[name] = "created"
        else:
            changes[name] = "missing"
    if (args.action in {"verify", "certify"} or upgrading) and pinned and lock.exists():
        from forge_release.onboarding_release import verify_release

        if args.offline:
            from forge_release.onboarding_release import verify_checksums

            if hashlib.sha256((args.offline / "SHA256SUMS").read_bytes()).hexdigest() != manifest:
                raise ValueError("Untrusted offline manifest")
            verify_checksums(args.offline, version)
        else:
            verify_release(repository, version, manifest=manifest)
        if upgrading and not changes:
            if args.dry_run:
                changes["ci/forge.lock"] = f"would upgrade to {version}"
            else:
                with tempfile.TemporaryDirectory(dir=lock.parent) as staging:
                    candidate = Path(staging) / "forge.lock"
                    candidate.write_text(files["ci/forge.lock"])
                    if lock.is_symlink() or lock.read_bytes() != original:
                        raise ValueError("Consumer lock changed during verification")
                    candidate.replace(lock)
    return changes


def main(root: Path, arguments: list[str]) -> int:
    """Audit a checkout or registered local siblings and report drift."""
    parser = argparse.ArgumentParser(prog="forge-ci consumer")
    parser.add_argument(
        "action",
        choices=["audit", "inventory", "status", "diff", "verify", "sync", "upgrade", "certify"],
    )
    parser.add_argument("--ecosystem", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--version")
    parser.add_argument("--distribution")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--offline", type=Path, help="Directory containing trusted release assets")
    args = parser.parse_args(arguments)
    if args.ecosystem and args.action in {"upgrade", "sync"}:
        parser.error("--ecosystem requires a read-only action")
    roots = [root]
    if args.ecosystem:
        registry = tomllib.loads((root / "repositories.toml").read_text())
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
            report[checkout.name] = review(checkout, args)
            if args.action == "inventory":
                lock = checkout / "ci/forge.lock"
                if lock.exists():
                    report[checkout.name].update(
                        {
                            "pin." + key: value
                            for key, value in tomllib.loads(lock.read_text()).items()
                            if key in {"repository", "version", "manifest"}
                        }
                    )
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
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


def setup(root: Path) -> int:
    """Provision configured extras and project-specific prerequisites."""
    config = tomllib.loads((root / "forge-ci.toml").read_text())
    consumer = config.get("consumer", {})
    extras = consumer.get("extras", [])
    if not isinstance(extras, list) or any(
        not isinstance(item, str) or not re.fullmatch("[a-zA-Z0-9_.-]+", item) for item in extras
    ):
        raise ValueError("Invalid consumer extras")
    if config["language"] in ("python", "mixed") and config.get("profile") != "application":
        command = [str(root / ".venv-quality/bin/forge-ci"), "setup"]
        for extra in extras:
            command.extend(["--extra", extra])
        subprocess.run(command, cwd=root, check=True)
    for command in hooks(consumer, "setup"):
        subprocess.run(command, cwd=root, check=True)
    return 0


def hooks(settings: dict[str, object], phase: str) -> list[list[str]]:
    """Accept explicit argument vectors only, without shell interpolation."""
    if not isinstance(settings, dict) or settings.keys() - {"extras", "setup", "validate"}:
        raise ValueError("Invalid consumer settings")
    commands = settings.get(phase, [])
    if not isinstance(commands, list) or any(
        not isinstance(argv, list) or not argv or any(not isinstance(arg, str) for arg in argv)
        for argv in commands
    ):
        raise ValueError(f"Invalid consumer {phase} hooks")
    return commands
