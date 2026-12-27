"""Apply approved maintenance in isolation, then qualify the exact candidate."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
from contextlib import chdir
from pathlib import Path
from typing import Any

from forge_ci.environment import activated_environment
from forge_ci.maintenance_paths import inventory, regular, rename
from forge_ci.policy import TOOL_VERSIONS
from forge_ci.publish import Publication, existing_snapshot, git, status
from forge_core.diagnostic_store import DiagnosticStore
from forge_core.live_report import LiveReport, StageEvent, active_report

POLICY = "forge-maintenance.toml"


def correction_mode(args: argparse.Namespace, *, hosted: bool, forwarded: bool) -> bool:
    """Select maintenance only for complete local invocations with policy authority."""
    requested = args.autonomous or args.dry_run
    protected = hosted or args.check or args.no_fix or args.profile == "release"
    if protected or args.evidence_repository is not None:
        if requested or args.push or args.sync:
            raise ValueError("Read-only qualification cannot apply corrections")
        return False
    root = args.repo.resolve()
    path = root / POLICY
    if path.is_symlink():
        raise ValueError("Unsafe maintenance policy")
    if not path.exists():
        if requested:
            raise ValueError(f"Missing {POLICY}")
        return False
    if (
        args.sync
        or forwarded
        or args.extra
        or args.static_only
        or args.skip_tests
        or args.suite
        or args.cache
        or args.profile == "quick"
        or args.explain_plan
    ):
        if requested or args.push or args.action == "fix":
            raise ValueError("Maintenance requires standalone local validate or fix")
        return False
    if args.include_existing or (args.push and args.dry_run):
        raise ValueError("Maintenance requires clean publication scope")
    settings = tomllib.loads(path.read_text())
    if args.push and settings.get("publish") is not True:
        raise ValueError("Publication authority denied")
    if not args.dry_run and settings.get("apply") is not True:
        if requested or args.push or args.action == "fix":
            raise ValueError("Maintenance authority denied")
        return False
    return True


def policy(root: Path) -> dict[str, Any]:
    """Require explicit authority for tool installs, file changes and publication."""
    if any(
        os.getenv(name) for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR")
    ):
        raise ValueError("Run maintenance outside Git hooks with a standard checkout")
    if POLICY not in inventory(root) or status(root):
        raise ValueError("Maintenance requires a clean checkout and tracked forge-maintenance.toml")
    config = tomllib.loads(regular(root, POLICY).read_text())
    if config.keys() - {
        "apply",
        "publish",
        "tools",
        "passes",
        "rename",
        "naming",
        "managed",
        "executable",
        "documents",
        "doxygen",
    }:
        raise ValueError("Unknown maintenance setting")
    for key in ("apply", "publish", "tools"):
        if type(config.get(key, False)) is not bool:
            raise ValueError(f"Expected boolean {key}")
    passes = config.setdefault("passes", 3)
    if type(passes) is not int or not 1 <= passes <= 5:
        raise ValueError("Expected 1 to 5 correction passes")
    for key in ("rename", "managed", "executable", "naming"):
        if not isinstance(config.setdefault(key, {}), dict):
            raise TypeError(f"Expected table {key}")
    for key in ("documents", "doxygen"):
        if not isinstance(config.setdefault(key, []), list) or not all(
            isinstance(v, str) for v in config[key]
        ):
            raise ValueError(f"Expected paths for {key}")
    return config


def reconcile(root: Path, config: dict[str, Any]) -> None:
    """Refresh only declared tracked assets, preserving Markdown hard breaks."""
    from forge_ci_engine.source_scope import configured_scope

    files = inventory(root) & {str(p) for p in configured_scope(root).files}

    def target(name: str) -> Path:
        if name not in files or name == POLICY:
            raise ValueError(f"Unmanaged target {name}")
        return regular(root, name)

    for name, spec in config["managed"].items():
        if (
            not isinstance(spec, dict)
            or set(spec) != {"source", "previous"}
            or not isinstance(spec["source"], str)
        ):
            raise ValueError("Expected managed source and previous SHA256")
        path = target(name)
        data = target(spec["source"]).read_bytes()
        original = path.read_bytes()
        if data != original:
            if hashlib.sha256(original).hexdigest() != spec["previous"]:
                raise ValueError(f"Unrecognized managed content {name}")
            path.write_bytes(data)
    for name in config["documents"]:
        path = target(name)
        text = path.read_bytes().decode()

        def trim(match: re.Match[str], filename: str = name) -> str:
            return "  " if filename.endswith(".md") and match[0].endswith("  ") else ""

        text = re.sub(
            r"[ \t]+(?=\r?$)",
            trim,
            text,
            flags=re.MULTILINE,
        )
        path.write_bytes((text.rstrip("\r\n") + ("\r\n" if "\r\n" in text else "\n")).encode())
    for name, enabled in config["executable"].items():
        if type(enabled) is not bool:
            raise ValueError("Expected executable boolean")
        target(name).chmod(0o755 if enabled else 0o644)
    for name in config["doxygen"]:
        from forge_ci.environment import platform_tool

        executable = platform_tool("doxygen")
        if not executable or name.startswith("-"):
            raise ValueError("Missing Doxygen or invalid configuration filename")
        path = target(name)
        version = (
            subprocess.check_output([executable, "--version"], text=True, timeout=15)
            .partition(" ")[0]
            .strip()
        )
        if version != TOOL_VERSIONS["doxygen"]:
            raise ValueError(f"Unexpected Doxygen {version}")
        if not path.read_text().startswith(f"# Doxyfile {version}"):
            subprocess.run([executable, "-u", name], cwd=root, check=True)


def correct(root: Path) -> int:
    """Delegate language handling to the existing fix command."""
    from forge_ci.cli import main

    saved = sys.argv
    try:
        with chdir(root):
            sys.argv = ["forge-ci", "fix", "--plain"]
            return main(_environment_checked=True, _correction_scope=True)
    finally:
        sys.argv = saved


def revalidate(root: Path, env: dict[str, str], report: LiveReport) -> int:
    """Stream qualification and preserve the child's diagnostics."""
    from forge_ci.native_diagnostics import run_followed

    env = {**env, "FORGE_STAGE_STREAM": "1", "FORGE_CLIPBOARD_MODE": "off"}
    profile = env.pop("FORGE_MAINTENANCE_PROFILE", "full")
    options = env.pop("FORGE_MAINTENANCE_OPTIONS", "").split()
    with tempfile.NamedTemporaryFile() as log:
        result = run_followed(
            log,
            report,
            subprocess.run,
            [
                sys.executable,
                "-I",
                "-m",
                "forge_ci",
                "validate",
                "--no-fix",
                "--profile",
                profile,
                "--plain",
                *options,
            ],
            cwd=root,
            env=env,
            check=False,
        )
        from forge_ci.clipboard import copy, sanitize_report
        from forge_ci.clipboard_session import submit
        from forge_core.diagnostics import compact_commands

        log.seek(0)
        diagnostic = compact_commands(sanitize_report(log.read()))
        submit(diagnostic, copy)
        if result.returncode and report.live is not None:
            print(diagnostic[-4096:].decode(errors="replace"), file=sys.stderr)
        return result.returncode


def maintain(
    root: Path, *, dry: bool, push: bool | None, plain: bool,
    profile: str = "full", no_cache_results: bool = False, live_tests: bool = False,
) -> int:
    """Correct a clean candidate and retain only qualified changes."""
    events: list[str] = []
    metrics = {"passes": 0, "renames": 0, "changed_paths": 0, "rollback": "none", "dry_run": dry}
    report = LiveReport(plain=plain, title=f"{root.name} | Repository maintenance")
    token = active_report.set(report)

    def announce(message: str) -> None:
        events.append(message)
        report.maintenance(message)

    outcome = "BLOCKED"
    metrics["publication"] = "not attempted"
    try:
        config = policy(root)
        if push is None:
            push = not dry and config.get("publish") is True
        if (not dry and not config.get("apply")) or (push and (dry or not config.get("publish"))):
            raise ValueError("Maintenance authority denied")
        sha = git(root, "rev-parse", "HEAD").strip()
        publication = Publication(root, include_existing=True) if push else None
        with tempfile.TemporaryDirectory(prefix="forge-fix-") as directory:
            candidate = Path(directory) / "candidate"
            git(root, "clone", "--quiet", "--no-local", "--", str(root), str(candidate))
            if git(candidate, "rev-parse", "HEAD").strip() != sha:
                raise ValueError("Revision changed")
            if any(
                line.startswith(b"160000") for line in git(candidate, "ls-files", "-s").splitlines()
            ) or any((candidate / name).is_symlink() for name in inventory(candidate)):
                raise ValueError("Maintenance requires regular files")
            names = rename(candidate, config["rename"], config["naming"])
            metrics["renames"] = len(names)
            for change in names:
                announce("Rename " + change)
            git(candidate, "add", "-A")
            if len(inventory(candidate)) != len(inventory(root)):
                raise ValueError("Ignored or conflicting rename destination")
            allowed = inventory(candidate)
            for index in range(config["passes"]):
                metrics["passes"] = index + 1
                label = f"Correction pass {index + 1}"
                report.stage(StageEvent(label, "RUN"))
                before = git(candidate, "write-tree")
                reconcile(candidate, config)
                code = correct(candidate)
                git(candidate, "add", "-u")
                if inventory(candidate) != allowed:
                    raise ValueError("Unexpected path change")
                after = git(candidate, "write-tree")
                changed = git(
                    candidate,
                    "diff",
                    "--name-only",
                    "-z",
                    before.strip().decode(),
                    after.strip().decode(),
                ).count(b"\0")
                announce(f"{label} | status {code} | {changed} paths corrected")
                report.stage(StageEvent(label, "FAIL" if code else "PASS"))
                if code == 130:
                    raise KeyboardInterrupt
                if before == after:
                    if code:
                        raise ValueError("Unresolved corrections")
                    break
            else:
                raise ValueError("Correction limit reached without convergence")
            patch = git(candidate, "diff", "--cached", "--binary", "--no-renames", "HEAD", "--")
            changes = git(candidate, "diff", "--cached", "--name-status", "HEAD").decode()
            metrics["changed_paths"] = len(changes.splitlines())
            announce(f"Planned {len(changes.splitlines())} paths | {len(names)} renames\n{changes}")
            if dry:
                outcome = "PARTIAL" if patch else "UNCHANGED"
                announce(f"{outcome} | preview only")
                return 0
            if status(root) or git(root, "rev-parse", "HEAD").strip() != sha:
                raise ValueError("Checkout changed during correction")
            env = activated_environment(Path(sys.executable))
            env["GIT_INDEX_FILE"] = str(Path(directory) / "index")
            git(root, "read-tree", "HEAD", env=env)
            git(root, "update-index", "--refresh", env=env)
            if patch:
                subprocess.run(
                    ["git", "apply", "--index", "--binary"],
                    input=patch,
                    cwd=root,
                    env=env,
                    check=True,
                )
            validation_env = dict(env)
            validation_env.pop("GIT_INDEX_FILE", None)
            expected = None
            try:
                expected = existing_snapshot(root)
                if expected[1] != patch:
                    raise ValueError("Candidate differs from planned changes")
                if publication:
                    publication.capture()
                selected_profile = "full" if patch or profile != "smart" else "smart"
                validation_env["FORGE_MAINTENANCE_PROFILE"] = selected_profile
                validation_env["FORGE_MAINTENANCE_OPTIONS"] = " ".join(
                    flag for flag, enabled in (
                        ("--no-cache-results", no_cache_results), ("--live-tests", live_tests)
                    ) if enabled
                )
                announce(f"Revalidating all configured stages | {selected_profile}")
                report.stage(StageEvent("Revalidation", "RUN"))
                result = revalidate(root, validation_env, report)
                report.stage(StageEvent("Revalidation", "FAIL" if result else "PASS"))
                if (
                    result
                    or existing_snapshot(root) != expected
                    or git(root, "rev-parse", "HEAD").strip() != sha
                ):
                    raise ValueError(f"Qualification failed or checkout changed ({result})")
            except BaseException:
                if patch:
                    unchanged = False
                    try:
                        unchanged = (
                            expected is not None
                            and existing_snapshot(root) == expected
                            and git(root, "rev-parse", "HEAD").strip() == sha
                        )
                    except (OSError, ValueError):
                        pass
                    if unchanged:
                        rollback = subprocess.run(
                            ["git", "apply", "--reverse", "--binary"],
                            cwd=root,
                            input=patch,
                            check=False,
                            env=validation_env,
                        )
                        unchanged = rollback.returncode == 0
                    metrics["rollback"] = "complete" if unchanged else "blocked"
                    announce(
                        "Rollback blocked by concurrent edits"
                        if not unchanged
                        else "Rollback complete"
                    )
                raise
            outcome = "PARTIAL"
            if publication and patch:
                report.stage(StageEvent("Publication", "RUN"))
                metrics["publication"] = "failed"
                try:
                    code = publication.finish()
                except BaseException:
                    report.stage(StageEvent("Publication", "FAIL"))
                    raise
                report.stage(StageEvent("Publication", "FAIL" if code else "PASS"))
                if not code:
                    metrics["publication"] = "published"
                    revision = git(root, "rev-parse", "HEAD").strip().decode()
                    branch = git(root, "symbolic-ref", "--short", "HEAD").strip().decode()
                    announce(f"Published {revision} | {branch}")
                else:
                    announce("Publication failed")
            else:
                code = 0
                metrics["publication"] = "disabled" if patch else "unchanged"
                announce(f"Publication {metrics['publication']}")
            if code:
                announce("PARTIAL | publication failed")
            else:
                outcome = "RESOLVED" if patch else "UNCHANGED"
                announce(outcome)
            return code
    except BaseException as exc:
        outcome = {"complete": "ROLLED BACK", "blocked": "PARTIAL"}.get(
            str(metrics["rollback"]), outcome
        )
        announce(f"{outcome} | {type(exc).__name__} | {exc}")
        raise
    finally:
        metrics["outcome"] = outcome
        interactive = report.live is not None
        active_report.reset(token)
        report.close()
        if interactive:
            print("\n".join(events), flush=True)
        if not dry:
            try:
                from forge_ci.clipboard import copy, sanitize_report
                from forge_ci.clipboard_session import combined_pending, replace_pending

                store = DiagnosticStore(root)
                payload = json.dumps(
                    {
                        "metrics": metrics,
                        "maintenance": [
                            sanitize_report(event.encode()).decode(errors="replace")
                            for event in events
                        ],
                    }
                ).encode()
                payload = combined_pending(payload)
                store.append(payload)
                replace_pending(payload, copy)
            except (OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
                print(f"Maintenance history unavailable: {exc}", file=sys.stderr)


def tools(root: Path, python: Path, *, push: bool = False) -> None:
    """Repair drift through the normal, platform-aware setup and baseline gates."""
    from forge_ci.environment import baseline_path, require_baseline, verify_interpreter
    from forge_ci.language import repository_language

    settings = policy(root)
    if push and not settings.get("publish"):
        raise ValueError("Publication authority denied")
    if not settings.get("tools") or not settings.get("apply"):
        return
    verify_interpreter(python)
    env = activated_environment(python)
    prefix = python.parent.parent
    lock = prefix.with_name(prefix.name + ".setup.lock")
    if lock.exists() or lock.is_symlink():
        raise ValueError("Quality environment setup active")
    if settings["doxygen"]:
        import forge_ci_engine
        from forge_ci.environment import is_termux, quality_python
        from forge_ci.native_tools import probe

        version = probe("doxygen").version
        if not version or version.split()[0] != TOOL_VERSIONS["doxygen"]:
            if python != quality_python(root) or is_termux():
                raise ValueError("Install policy Doxygen with a trusted platform package")
            print(f"Updating Doxygen {version} to {TOOL_VERSIONS['doxygen']}", flush=True)
            installer = Path(forge_ci_engine.__file__).with_name("install_quality_doxygen.sh")
            subprocess.run(["bash", str(installer), str(root)], check=True, env=env)
    checks = ["forge_ci.dependencies", "forge_ci.revisions"]
    if repository_language(root) in {"python", "mixed"}:
        checks.append("forge_ci.verify_tools")

    def check_dependencies() -> None:
        for module in checks:
            subprocess.run(
                [
                    str(python),
                    "-I",
                    "-m",
                    module,
                    *(["check"] if module.endswith("revisions") else []),
                ],
                cwd=root,
                env=env,
                check=True,
            )

    try:
        require_baseline(root, python)
        check_dependencies()
    except (ValueError, subprocess.CalledProcessError) as exc:
        print(f"Tool and dependency reconciliation | {exc}", flush=True)
        baseline_path(root, prefix).unlink(missing_ok=True)
        if repository_language(root) in {"c", "cpp"}:
            subprocess.run(
                [str(python), "-I", "-m", "forge_ci.revisions", "sync", "--environment", "quality"],
                cwd=root,
                env=env,
                check=True,
            )
        subprocess.run(
            [str(python), "-I", "-m", "forge_ci", "setup-tools"], cwd=root, env=env, check=True
        )
        check_dependencies()
