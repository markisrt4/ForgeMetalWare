"""Apply approved maintenance in isolation, then qualify the exact candidate."""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
from contextlib import chdir
from pathlib import Path
from typing import Any

from forge_ci.environment import activated_environment
from forge_ci.maintenance_assets import POLICY, reconcile
from forge_ci.maintenance_escapes import reconcile_escapes
from forge_ci.maintenance_inventory import (
    check_candidate,
    entries,
    isolate_links,
    kind,
    protected_entries,
)
from forge_ci.maintenance_paths import inventory, regular, rename
from forge_ci.policy import TOOL_VERSIONS
from forge_ci.publish import Publication, existing_snapshot, git, staging_paths, status
from forge_ci_engine.source_scope import configured_scope
from forge_core.diagnostic_store import DiagnosticStore
from forge_core.live_report import LiveReport, StageEvent, active_report


def _native_format_default(root: Path) -> bool:
    """Limit implicit formatting to a clean checkout with an owned style and policy."""
    from forge_ci.language import repository_language

    if any(
        os.getenv(key) for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR")
    ):
        return False
    if (root / POLICY).exists() or (root / POLICY).is_symlink() or not (root / ".git").exists():
        return False
    for name in (".clang-format", "forge-ci.toml"):
        path = root / name
        if path.is_symlink() or not path.is_file():
            return False
    return (
        repository_language(root) in {"c", "cpp", "mixed"}
        and not status(root)
        and {".clang-format", "forge-ci.toml"} <= inventory(root)
    )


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
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Unsafe maintenance policy {POLICY} ({kind(root, POLICY)})")
    managed = path.exists()
    if not managed and requested:
        raise ValueError(f"Missing {POLICY}")
    if not managed and (args.action != "validate" or args.push):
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
    if not managed:
        return _native_format_default(root)
    settings = tomllib.loads(path.read_text())
    if args.push and settings.get("publish") is not True:
        raise ValueError("Publication authority denied")
    if not args.dry_run and settings.get("apply") is not True:
        if requested or args.push or args.action == "fix":
            raise ValueError("Maintenance authority denied")
        return False
    return True


def policy(root: Path, *, local: bool = False, native_only: bool = False) -> dict[str, Any]:
    """Require explicit authority for tool installs, file changes and publication."""
    if any(
        os.getenv(name) for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR")
    ):
        raise ValueError("Run maintenance outside Git hooks with a standard checkout")
    if native_only:
        if not _native_format_default(root):
            raise ValueError("Native formatting requires a clean checkout and tracked style")
        config: dict[str, Any] = {"apply": True, "publish": False, "tools": False}
    else:
        if POLICY not in inventory(root) or (not local and status(root)):
            raise ValueError(
                "Maintenance requires a clean checkout and tracked forge-maintenance.toml"
            )
        if local and git(root, "diff", "HEAD", "--", POLICY, "forge-ci.toml"):
            raise ValueError("Commit or restore policy edits before applying managed corrections")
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


def correct(root: Path, *, native_only: bool = False) -> int:
    """Delegate language handling to the existing fix command."""
    from forge_ci.cli import main

    saved = sys.argv
    try:
        with chdir(root):
            if native_only:
                from forge_ci.native_publication import native_settings

                config = tomllib.loads(regular(root, "forge-ci.toml").read_text())
                sys.argv = ["forge-ci", "format", "--plain"]
                return main(_config=native_settings(config), _candidate=True)
            sys.argv = ["forge-ci", "fix", "--plain"]
            return main(_environment_checked=True, _correction_scope=True, _candidate=True)
    finally:
        sys.argv = saved


def revalidate(root: Path, env: dict[str, str], report: LiveReport) -> int:
    """Stream qualification and preserve the child's diagnostics."""
    env = env.copy()
    profile = env.pop("FORGE_MAINTENANCE_PROFILE", "full")
    options = env.pop("FORGE_MAINTENANCE_OPTIONS", "").split()
    return stream_command(
        root,
        env,
        report,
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
    )


class QualificationFailure(ValueError):
    """Propagate qualification status independently of the correction outcome."""

    def __init__(self, status: int) -> None:
        super().__init__(f"Qualification failed ({status})")
        self.status = status


def stream_command(root: Path, env: dict[str, str], report: LiveReport, command: list[str]) -> int:
    """Follow setup and qualification on the same terminal."""
    from forge_ci.native_diagnostics import run_followed

    env = {**env, "FORGE_STAGE_STREAM": "1", "FORGE_CLIPBOARD_MODE": "off"}
    with tempfile.NamedTemporaryFile(prefix="forge-stage-", suffix=".log", delete=False) as log:
        result = run_followed(
            log,
            report,
            subprocess.run,
            command,
            cwd=root,
            env=env,
            check=False,
        )
        from forge_ci.clipboard import copy, sanitize_report
        from forge_ci.clipboard_session import submit
        from forge_core.clipboard import report_header
        from forge_core.clipboard_progress import qualification_report
        from forge_core.diagnostics import compact_commands, fit_report

        log.seek(0)
        header = report_header(root, f"Command exit: {result.returncode}", log.name)
        diagnostic = compact_commands(sanitize_report(header + qualification_report(log.read())))
        if result.returncode:
            report.maintenance(f"Diagnostic log: {log.name}")
        submit(diagnostic, copy)
        if result.returncode and report.live is not None:
            print(fit_report(diagnostic, 4096).decode(errors="replace"), file=sys.stderr)
        return result.returncode


def maintain(
    root: Path,
    *,
    dry: bool,
    push: bool | None,
    plain: bool,
    profile: str = "full",
    no_cache_results: bool = False,
    live_tests: bool = False,
    workers: str | None = None,
    local_action: str | None = None,
) -> int:
    """Apply a checked candidate and roll back failed transactional qualification."""
    if local_action not in (None, "fix", "quality", "validate") or (local_action and push):
        raise ValueError("Local correction mode cannot publish")
    native_only = local_action == "validate"
    local = local_action in {"fix", "quality"}
    events: list[str] = []
    metrics = {"passes": 0, "renames": 0, "changed_paths": 0, "rollback": "none", "dry_run": dry}
    report = LiveReport(plain=plain, title=f"{root.name} | Repository maintenance")
    token = active_report.set(report)

    def announce(message: str) -> None:
        events.append(message)
        report.maintenance(message)

    outcome = "BLOCKED"
    qualification = "skipped"
    metrics["publication"] = "not attempted"
    try:
        config = policy(root, local=local, native_only=native_only)
        if local:
            push = False
        elif push is None:
            push = not dry and config.get("publish") is True
        if (not dry and not config.get("apply")) or (push and (dry or not config.get("publish"))):
            raise ValueError("Maintenance authority denied")
        sha = git(root, "rev-parse", "HEAD").strip()
        original = entries(root)
        gitlinks = tuple(name for name, entry in original.items() if entry.mode == b"160000")
        initial = existing_snapshot(root, gitlinks=gitlinks) if local else None
        publication = Publication(root, include_existing=True, gitlinks=gitlinks) if push else None
        with tempfile.TemporaryDirectory(prefix="forge-fix-") as directory:
            candidate = Path(directory) / "candidate"
            git(
                root,
                "clone",
                "--quiet",
                "--no-local",
                "--no-recurse-submodules",
                "--",
                str(root),
                str(candidate),
            )
            if git(candidate, "rev-parse", "HEAD").strip() != sha:
                raise ValueError("Revision changed")
            committed = entries(candidate)
            opaque = tuple(
                name for name, entry in committed.items() if entry.kind != "regular file"
            )
            if any(
                original.get(name) != committed.get(name)
                for name in set(original) | set(committed)
                if name in opaque or (name in original and original[name].kind != "regular file")
            ):
                raise ValueError("Existing changes to opaque index entries")
            if opaque and git(root, "--literal-pathspecs", "diff", "HEAD", "--", *opaque):
                raise ValueError("Existing changes to opaque working tree entries")
            if initial and initial[1]:
                subprocess.run(
                    ["git", "apply", "--index", "--binary"],
                    cwd=candidate,
                    input=initial[1],
                    check=True,
                )
            baseline = entries(candidate)
            if not local and baseline != original:
                raise ValueError("Index changed during maintenance")
            base_tree = git(candidate, "write-tree").strip().decode()
            original_paths = set(baseline)
            owned_before = set(configured_scope(candidate).files)
            protected = protected_entries(candidate, baseline)
            isolate_links(candidate, baseline)
            names = rename(candidate, config["rename"], config["naming"])
            metrics["renames"] = len(names)
            for change in names:
                announce("Rename " + change)
            git(candidate, "add", "-A", "--", *staging_paths(opaque))
            allowed = check_candidate(candidate, protected)
            if len(allowed) != len(original_paths):
                raise ValueError("Ignored or conflicting rename destination")
            for index in range(config["passes"]):
                metrics["passes"] = index + 1
                label = f"Correction pass {index + 1}"
                report.stage(StageEvent(label, "RUN"))
                before = git(candidate, "write-tree")
                if native_only:
                    code = correct(candidate, native_only=True)
                else:
                    reconcile(candidate, config)
                    for correction in reconcile_escapes(candidate):
                        announce(correction)
                    code = correct(candidate)
                git(candidate, "add", "-u", "--", *staging_paths(opaque))
                check_candidate(candidate, protected, allowed)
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
            affected = git(
                candidate, "diff", "--cached", "--name-only", "--no-renames", "-z", base_tree
            )
            owned_after = set(configured_scope(candidate).files)
            for item in affected.split(b"\0"):
                if not item:
                    continue
                path = Path(os.fsdecode(item))
                if (
                    (str(path) in original_paths and path not in owned_before)
                    or (str(path) in allowed and path not in owned_after)
                    or path == Path(POLICY)
                ):
                    raise ValueError(f"Correction outside managed scope: {path}")
            patch = git(candidate, "diff", "--cached", "--binary", "--no-renames", base_tree, "--")
            planned = git(candidate, "diff", "--cached", "--binary", "--no-renames", "HEAD", "--")
            changes = git(candidate, "diff", "--cached", "--name-status", base_tree).decode()
            metrics["changed_paths"] = len(changes.splitlines())
            announce(f"Planned {len(changes.splitlines())} paths | {len(names)} renames\n{changes}")
            if dry:
                outcome = "PARTIAL" if patch else "UNCHANGED"
                announce(f"{outcome} | preview only")
                return 0
            changed_during_plan = (
                existing_snapshot(root, gitlinks=gitlinks) != initial
                if local
                else bool(status(root))
            )
            if changed_during_plan or git(root, "rev-parse", "HEAD").strip() != sha:
                raise ValueError("Checkout changed during correction")
            env = activated_environment(Path(sys.executable))
            env["GIT_INDEX_FILE"] = str(Path(directory) / "index")
            git(root, "read-tree", "HEAD", env=env)
            if initial and initial[1]:
                git(root, "add", "-A", "--", *staging_paths(gitlinks), env=env)
                if git(root, "write-tree", env=env).strip().decode() != base_tree:
                    raise ValueError("Working tree changed before correction")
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
                expected = existing_snapshot(root, gitlinks=gitlinks)
                if expected[1] != planned or git(root, "rev-parse", "HEAD").strip() != sha:
                    expected = None
                    raise ValueError("Candidate differs from planned changes")
                correction_state = "retained" if local else "pending qualification"
                announce(f"Corrections: {correction_state}" if patch else "Corrections: unchanged")
                if local_action == "fix":
                    outcome = "RETAINED" if patch else "UNCHANGED"
                    announce("Qualification: skipped (fix only)")
                    return 0
                if publication:
                    publication.capture()
                selected_profile = (
                    profile
                    if profile == "release"
                    else ("full" if patch or profile != "smart" else "smart")
                )
                validation_env["FORGE_MAINTENANCE_PROFILE"] = selected_profile
                validation_env["FORGE_MAINTENANCE_OPTIONS"] = " ".join(
                    flag
                    for flag, enabled in (
                        ("--no-cache-results", no_cache_results),
                        ("--live-tests", live_tests),
                    )
                    if enabled
                )
                if workers is not None:
                    validation_env["FORGE_MAINTENANCE_OPTIONS"] += f" --workers {workers}"
                announce(f"Revalidating all configured stages | {selected_profile}")
                report.phase("Revalidation")
                result = revalidate(root, validation_env, report)
                qualification = "failed" if result else "passed"
                report.phase("Repository maintenance")
                if (
                    existing_snapshot(root, gitlinks=gitlinks) != expected
                    or git(root, "rev-parse", "HEAD").strip() != sha
                ):
                    raise ValueError(f"Qualification failed or checkout changed ({result})")
                if result:
                    announce(f"Qualification: failed ({result})")
                    raise QualificationFailure(result)
                announce("Qualification: passed")
                if not local and patch:
                    announce("Corrections: retained")
            except BaseException as failure:
                if local and isinstance(failure, QualificationFailure):
                    outcome = "RETAINED" if patch else "UNCHANGED"
                    raise
                if patch:
                    unchanged = False
                    try:
                        unchanged = (
                            expected is not None
                            and existing_snapshot(root, gitlinks=gitlinks) == expected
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
                report.phase("Publication")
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
        metrics["qualification"] = qualification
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
                payload = combined_pending(payload, qualification_failed=qualification == "failed")
                if b"\n" in payload:
                    header = f"Outcome: {outcome} | Qualification: {qualification}\n"
                    payload = header.encode() + payload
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
        from forge_ci.environment_health import project_required

        action = "setup" if project_required(root) else "setup-tools"
        if action == "setup":
            config = tomllib.loads((root / "forge-ci.toml").read_text())
            if config.get("profile") == "application" or config.get("consumer", {}).get(
                "provision"
            ):
                raise ValueError(
                    "Refresh project dependencies with the configured consumer setup"
                ) from exc
        command = [str(python), "-I", "-m", "forge_ci", action]
        report = active_report.get()
        if report is not None and report.live is not None:
            report.phase("Provisioning")
            status_code = stream_command(root, env, report, command)
            if status_code:
                raise subprocess.CalledProcessError(status_code, command) from exc
        else:
            subprocess.run(command, cwd=root, env=env, check=True)
        check_dependencies()
