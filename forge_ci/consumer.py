"""Review canonical consumer files without running checkout code."""

import argparse
import difflib
import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

from forge_ci.agent_policy import reconcile
from forge_ci.onboarding_templates import consumer_files
from forge_ci.registry import valid_repository


def review(root: Path, args: argparse.Namespace) -> dict[str, str]:
    """Preserve customizations outside the managed policy."""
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
    pin = tomllib.loads(lock.read_text()) if lock.exists() else {}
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
    if config.exists():
        hooks(settings.get("consumer", {}), "validate")
        hooks(settings.get("consumer", {}), "setup")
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
    files.pop("AGENTS.md")
    changes = reconcile(
        root,
        apply=args.action == "sync" and not args.dry_run and pinned and config.exists(),
        diff=args.action == "diff",
    )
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
            before = path.read_text() if path.exists() else ""
            changes[name] = "".join(
                difflib.unified_diff(
                    before.splitlines(True), expected.splitlines(True), name, name + ".proposed"
                )
            )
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
    if args.action == "verify" and pinned and lock.exists():
        from forge_release.onboarding_release import verify_release

        verify_release(repository, version, manifest=manifest)
    return changes


def main(root: Path, arguments: list[str]) -> int:
    """Audit a checkout or registered local siblings and report drift."""
    parser = argparse.ArgumentParser(prog="forge-ci consumer")
    parser.add_argument("action", choices=["audit", "diff", "verify", "sync"])
    parser.add_argument(
        "--shared", action="store_true", help="Preview or sync the shared platform contract"
    )
    parser.add_argument("--agents-only", action="store_true", help="Only manage AGENTS.md")
    parser.add_argument("--ecosystem", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--version")
    parser.add_argument("--distribution")
    parser.add_argument("--manifest-sha256")
    args = parser.parse_args(arguments)
    if args.ecosystem and args.action != "audit":
        parser.error("--ecosystem only supports audit")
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
            if args.agents_only:
                report[checkout.name] = reconcile(
                    checkout,
                    apply=args.action == "sync" and not args.dry_run,
                    diff=args.action == "diff",
                )
            elif args.shared or (checkout / "forge.toml").exists():
                from forge_core.ecosystem import contract, profile
                from forge_core.platform import diagnostics, resolve, snapshot

                changes = migrate(
                    checkout,
                    apply=args.action == "sync" and not args.dry_run,
                    diff=args.action == "diff",
                )
                if args.action != "sync":
                    for item in diagnostics(checkout)["legacy"]:
                        changes[item] = "legacy installation, review before removal"
                try:
                    resolve(snapshot(), contract(checkout, profile()))
                except ValueError as exc:
                    changes["platform"] = str(exc)
                report[checkout.name] = changes
            else:
                report[checkout.name] = review(checkout, args)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
            report[checkout.name] = {"error": str(exc)}
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for repo, changes in report.items():
            print(repo, "OK" if not changes else "")
            for path, detail in changes.items():
                print(f"  {path}  {detail}")
    successful = {"created", "updated"}
    return int(any(value not in successful for row in report.values() for value in row.values()))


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
            if available and "extras" not in consumer:
                raise ValueError(
                    "Select [consumer] extras explicitly in forge-ci.toml "
                    "(use [] for base dependencies only). Available: "
                    + ", ".join(sorted(available))
                )
        python = os.environ.get("FORGE_PROJECT_PYTHON")
        command = (
            [python, "-I", "-m", "forge_ci", "setup"]
            if python
            else [str(root / ".venv-quality/bin/forge-ci"), "setup"]
        )
        for extra in extras:
            command.extend(["--extra", extra])
        from forge_ci.environment import is_termux
        from forge_ci.native_packages import PACKAGES
        from forge_ci.revisions import declarations

        native = sorted(
            name
            for name, dep in declarations(root, tuple(extras)).items()
            if name in PACKAGES and not dep.optional and not dep.source
        )
        if python and is_termux() and native:
            with tempfile.TemporaryDirectory(prefix="forge-consumer-") as directory:
                constraints = Path(directory) / "native.txt"
                subprocess.run(
                    [python, "-I", "-m", "forge_ci.native_packages", str(constraints), *native],
                    cwd=root,
                    check=True,
                )
                env = dict(os.environ)
                existing = env.get("PIP_CONSTRAINT")
                env["PIP_CONSTRAINT"] = (
                    f"{existing} {constraints}" if existing else str(constraints)
                )
                subprocess.run(command, cwd=root, env=env, check=True)
        else:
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


def shared_files(root: Path) -> dict[str, str]:
    """Reuse legacy project configuration with platform-neutral launchers."""
    config = root / "forge-ci.toml"
    if config.is_file():
        language = tomllib.loads(config.read_text()).get("language", "python")
    else:
        native = (root / "CMakeLists.txt").is_file()
        python = (root / "pyproject.toml").is_file()
        language = "mixed" if python and native else "cpp" if native else "python"
        if (
            native
            and not python
            and re.search(r"(?i)\bLANGUAGES\s+C\s*\)", (root / "CMakeLists.txt").read_text())
        ):
            language = "c"
    source = "src" if (root / "src").is_dir() else "."
    template = consumer_files(
        "src",
        "interfaces",
        "standalone/platform",
        "0.12.2",
        language=language,
        native_root=source,
        quality_extras=[],
    )
    shell = '#!/usr/bin/env bash\nset -euo pipefail\ncd "$(dirname "$0")/.."\n'
    files = {
        "forge.toml": '[platform]\nminimum = "0.12.2"\nchannel = "stable"\n',
        "forge-ci.toml": template["forge-ci.toml"].replace(
            'module_root = "src"', f'module_root = "{source}"'
        ),
        "ci/forge": shell + 'exec forge-ci "$@"\n',
        "ci/dev_check.sh": shell + 'exec forge-ci validate "$@"\n',
        "ci/setup_quality_env.sh": shell + 'exec forge init --provision "$@"\n',
        "ci/open_pr.sh": shell + 'exec forge-ci open-pr "$@"\n',
    }
    if "Doxyfile" in template:
        files["Doxyfile"] = template["Doxyfile"]
    return files


def migrate(root: Path, *, apply: bool = False, diff: bool = False) -> dict[str, str]:
    """Sync policy and add missing files. Divergent wrappers require deliberate migration."""
    for name in ("ci", "forge-ci.toml", "forge.toml", "CMakeLists.txt"):
        if (root / name).is_symlink():
            raise ValueError(f"Unsafe migration path {name}")
    files = shared_files(root)
    result = reconcile(root, apply=apply, diff=diff)
    for name, text in files.items():
        path = root / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Unsafe migration path {name}")
        if path.exists():
            if not name.startswith("ci/"):
                continue
            if path.read_bytes() == text.encode():
                if not os.access(path, os.X_OK):
                    result[name] = "missing executable bit"
                continue
        if diff:
            result[name] = "".join(
                difflib.unified_diff(
                    path.read_text().splitlines(True) if path.exists() else [],
                    text.splitlines(True),
                    name,
                    name + ".proposed",
                )
            )
        elif path.exists():
            result[name] = "divergent, preserved"
        elif apply:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x") as stream:
                stream.write(text)
            if name.startswith("ci/"):
                path.chmod(0o755)
            result[name] = "created"
        else:
            result[name] = "missing"
    return result
