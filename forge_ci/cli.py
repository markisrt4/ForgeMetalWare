"""Run shared Python quality gates in an existing project environment."""

from __future__ import annotations

import os
import shlex
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from typing import IO, Any

from forge_ci.aggregate import (
    diagnostic_ranges,
    mandatory_ruff,
    prerequisite,
    stage_name,
    stage_outcome,
    validation_summary,
)
from forge_ci.cli_arguments import configure_display, quality_parser, validation_profile
from forge_ci.clipboard import bounded_report, copy, quality_report
from forge_ci.clipboard_session import session, submit
from forge_ci.command_dispatch import dispatch, setup_options
from forge_ci.environment import (
    activated_environment,
    baseline_path,
    is_termux,
    provision,
    qualify_environment,
    require_baseline,
    ruff_executable,
)
from forge_ci.gui_display import display_environment
from forge_ci.live_output import display_test_output
from forge_ci.policy import DOCUMENTATION_WARNING, effective_severity, warning_codes
from forge_ci.publish import Publication, identity, record_corrections, resumable
from forge_ci.publish import status as git_status
from forge_ci.python_adapter import commands
from forge_ci.python_policy import parse_python_policy
from forge_ci.stage_cache import StageCache
from forge_ci.static_commands import validator
from forge_ci.synchronize import synchronize
from forge_ci.test_discovery import discover
from forge_ci.types_fix import fix_types
from forge_core.diagnostic_store import DiagnosticStore
from forge_core.diagnostics import command_summary, outcome_detail
from forge_core.executions import performance_line, record, revision
from forge_core.lifecycle import describe_exit
from forge_core.live_report import LiveReport, StageEvent, active_report
from forge_core.process_control import cancel_process
from forge_core.quality_environment import setup_action
from forge_core.resources import THREAD_LIMITS, limit_nested


def qualification_argv(
    root: Path, workers: str | None, plain: bool, *, force: bool = False
) -> list[str]:
    """Release already disables development caches. Forward explicit refresh requests."""
    argv = ["forge-ci", "--repo", str(root), "validate", "--profile", "release"]
    if force:
        argv.extend(["--force", "--no-cache-results"])
    if plain:
        argv.append("--plain")
    if workers is not None:
        argv.extend(["--workers", workers])
    return argv


def hosted_display() -> bool:
    """Keep hosted and streamed qualification output noninteractive."""
    return os.getenv("FORGE_STAGE_STREAM") == "1" or any(
        os.environ.get(key, "").lower() in {"1", "true"} for key in ("CI", "GITHUB_ACTIONS")
    )


def main(
    *,
    _config: dict[str, Any] | None = None,
    _publication: Publication | None = None,
    _correction_scope: bool = False,
    _candidate: bool = False,
    _environment_checked: bool = False,
) -> int:
    """Execute quality gates with one automatic clipboard delivery."""
    if options := setup_options(sys.argv[1:]):
        from forge_ci.consumer import parse_setup

        parse_setup(options)
    os.environ["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    from forge_core.terminal import dashboard, enabled

    arguments = sys.argv[1:]
    index = 2 if arguments[:1] == ["--repo"] else 0
    action = arguments[index] if len(arguments) > index else ""
    dashboard_actions = {
        "setup",
        "setup-tools",
        "sync-tools",
        "create-env",
        "fix",
        "validate",
        "quality",
        "static",
        "consumer-setup",
    }
    if (
        action in dashboard_actions
        and not {"--plain", "--quiet", "--json", "--help", "-h"}.intersection(arguments)
        and enabled()
    ):
        with dashboard(action):
            status = main(
                _config=_config,
                _publication=_publication,
                _correction_scope=_correction_scope,
                _environment_checked=_environment_checked,
            )
        result = describe_exit(status, [])
        if status:
            print(outcome_detail(result))
        print(f"{result.stage} | {action} | exit {status}")
        return status
    previous_display = os.environ.get("FORGE_CI_DISPLAY")
    try:
        with session(), ExitStack() as stack:
            return _main(
                stack,
                _config=_config,
                _publication=_publication,
                _correction_scope=_correction_scope,
                _candidate=_candidate,
                _environment_checked=_environment_checked,
            )
    finally:
        if previous_display is None:
            os.environ.pop("FORGE_CI_DISPLAY", None)
        else:
            os.environ["FORGE_CI_DISPLAY"] = previous_display


def _main(
    dashboard_stack: ExitStack,
    *,
    _config: dict[str, Any] | None = None,
    _publication: Publication | None = None,
    _correction_scope: bool = False,
    _candidate: bool = False,
    _environment_checked: bool = False,
) -> int:
    """Execute a configured repository's quality gates."""
    arguments = sys.argv[1:]
    if "--quiet" in arguments[: arguments.index("--") if "--" in arguments else len(arguments)]:
        original_args = sys.argv
        arguments.remove("--quiet")
        try:
            sys.argv = [original_args[0], *arguments]
            with open(os.devnull, "w") as sink, redirect_stdout(sink):
                return main(
                    _config=_config,
                    _publication=_publication,
                    _correction_scope=_correction_scope,
                    _candidate=_candidate,
                    _environment_checked=_environment_checked,
                )
        finally:
            sys.argv = original_args
    dispatched = dispatch(arguments)
    if dispatched is not None:
        return dispatched
    parser = quality_parser()
    arguments = sys.argv[1:]
    separator = arguments.index("--") if "--" in arguments else len(arguments)
    args = parser.parse_args(arguments[:separator])
    if args.display is not None:
        os.environ["FORGE_CI_DISPLAY"] = args.display
    local_action = (
        args.action
        if args.action in {"fix", "quality"} and not (args.autonomous or args.push or args.dry_run)
        else None
    )
    forwarded = arguments[separator + 1 :]
    if (
        args.advanced
        and args.dry_run
        and (args.action != "fix" or args.push or args.sync or forwarded or args.extra)
    ):
        parser.error("Advanced dry run requires standalone fix without publication")
    if args.advanced and (args.action != "fix" or forwarded or args.extra):
        parser.error("--advanced requires fix without forwarded arguments or extras")
    if not args.advanced and (
        args.rule or (args.dry_run and args.action not in {"init", "validate", "fix"})
    ):
        parser.error("--dry-run requires init, validate or fix; --rule requires fix --advanced")
    if args.action != "init" and any(
        (
            args.update,
            args.language,
            args.project_profile,
            args.module_root,
            args.native_root,
            args.cmake_directory,
        )
    ):
        parser.error("Consumer policy generation options require init")
    hosted = any(
        os.environ.get(key, "").lower() in {"1", "true"} for key in ("CI", "GITHUB_ACTIONS")
    )
    from forge_ci.cli_arguments import native_selection

    filters, targeted = native_selection(
        parser, args, hosted or bool(forwarded) or _publication is not None
    )
    if args.no_extras and args.action != "setup":
        parser.error("--no-extras requires setup")
    requested_action = args.action
    complete = validation_profile(
        parser, args, arguments[:separator], hosted, _publication is not None, bool(forwarded)
    )
    if (
        requested_action in {"fix", "quality"}
        and args.action == "validate"
        and not (args.check or args.no_fix)
    ):
        reason = "hosted validation" if hosted else "release certification"
        if requested_action == "fix":
            parser.error(f"Cannot apply corrections during read-only {reason}")
        print(f"Read-only {reason} | corrections and publication disabled", file=sys.stderr)
    if args.action in {"fix", "validate"} and not args.advanced:
        from forge_ci.maintenance import correction_mode

        if targeted or _config is not None or _correction_scope or _environment_checked:
            args.autonomous = False
        else:
            try:
                args.autonomous = correction_mode(args, hosted=hosted, forwarded=bool(forwarded))
                if args.autonomous and not (args.repo / "forge-maintenance.toml").exists():
                    local_action = "validate"
            except (ValueError, TypeError, OSError) as exc:
                print(f"BLOCKED | {exc}", file=sys.stderr)
                return 2
    elif args.autonomous:
        parser.error("--autonomous requires standalone validate or fix")
    elif args.advanced and not args.dry_run and (args.repo / "forge-maintenance.toml").exists():
        parser.error("BLOCKED | managed repositories require transactional fix")
    if args.evidence_repository is not None and (
        not args.evidence_repository
        or args.action != "validate"
        or args.profile not in {"full", "release"}
        or args.push
        or hosted
        or args.sync
        or args.extra
        or args.suite
        or args.cache
        or args.explain_plan
        or forwarded
    ):
        parser.error(
            "--evidence-repository requires standalone local validate --profile full or release"
        )
    if args.cache == "preview":
        if (
            args.action != "test"
            or hosted
            or args.push
            or args.sync
            or args.force
            or args.no_cache_results
            or forwarded
            or args.changed_tests
            or args.live_tests
        ):
            parser.error("Cache preview requires a cacheable local test command")
    elif args.cache:
        if args.push or hosted or complete or args.action != "validate":
            parser.error("Cache management requires local validate")
        cache_store = StageCache(args.repo.resolve(), dict(os.environ))
        if args.cache == "clear":
            from forge_ci_engine.incremental import reset

            reset(cache_store.directory)
        for entry in cache_store.directory.glob("*.json"):
            print(entry.name)
            if args.cache == "clear":
                entry.unlink(missing_ok=True)
        return 0
    if args.static_only and args.action not in {"validate", "fix"}:
        parser.error("--static-only requires validate")
    if args.suite and args.action != "test":
        parser.error("--suite requires test")
    if forwarded and args.action not in {
        "check",
        "format",
        "fix",
        "types",
        "types-fix",
        "test",
    }:
        parser.error("Forwarded arguments require check, format, fix, types, types-fix or test")
    if forwarded and args.action != "test" and any(item.startswith("-") for item in forwarded):
        parser.error("Ruff and mypy forwarding accepts paths only")
    root = args.repo.resolve()
    if args.check_ssh and args.action != "doctor":
        parser.error("--check-ssh requires doctor")
    if args.action == "doctor":
        from forge_core.ssh import local_status, preflight

        print(local_status(root, args.remote))
        if args.check_ssh:
            try:
                count = preflight(root, args.remote)
            except ValueError as exc:
                print(exc, file=sys.stderr)
                return 1
            print(
                f"{count} SSH destinations readable. Write authorization unverified."
                if count
                else "No SSH destinations."
            )
            return 0
    if args.action == "create-env":
        if args.extra:
            parser.error("--extra is only supported by setup")
        try:
            interpreter = provision(root)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            parser.error(str(exc))
        print(f"Quality interpreter: {interpreter}")
        return 0
    if args.action in {"init", "policy-preflight"}:
        from forge_ci.consumer_policy import initialize, preflight_policy

        if args.extra or args.push or args.sync or forwarded:
            parser.error("Policy management does not execute project tools or accept extras")
        try:
            if args.action == "policy-preflight":
                path = root / "forge-ci.toml"
                if path.is_symlink() or not path.is_file():
                    raise ValueError("Missing or unsafe forge-ci.toml; run forge-ci init")
                preflight_policy(root, tomllib.loads(path.read_text()))
                print("Consumer policy preflight passed.")
                return 0
            return initialize(
                root,
                language=args.language,
                profile=args.project_profile,
                python_roots=args.module_root,
                native_roots=args.native_root,
                cmake_directory=args.cmake_directory,
                update=args.update,
                dry_run=args.dry_run,
            )
        except (OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
            parser.error(str(exc))

    def start_dashboard() -> None:
        """Only the selected interpreter owns the interactive terminal."""
        if (
            active_report.get() is None
            and args.action in {"validate", "fix", "quality", "test", "check"}
            and sys.stdout.isatty()
            and not (args.plain or args.verbose or hosted_display())
        ):
            owner = LiveReport(title=f"{root.name} | {args.action}")
            dashboard_stack.callback(owner.close)
            token = active_report.set(owner)
            dashboard_stack.callback(active_report.reset, token)

    if _config is None and not _environment_checked:
        try:
            if args.autonomous and not args.dry_run and not local_action:
                from forge_ci.environment import selected_python
                from forge_ci.maintenance import tools

                selected = selected_python(root)
                if selected is not None and selected == Path(sys.executable):
                    start_dashboard()
                    tools(root, selected, push=args.push)
            delegation = arguments
            if (
                args.autonomous
                and not local_action
                and not ({"--transactional", "--autonomous"} & set(arguments[:separator]))
            ):
                delegation = [*arguments[:separator], "--autonomous", *arguments[separator:]]
            delegated = qualify_environment(root, args.action, delegation, hosted=hosted)
            if delegated is not None:
                return delegated
        except (OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            if args.autonomous and isinstance(exc, subprocess.CalledProcessError):
                print(f"BLOCKED | {exc}", file=sys.stderr)
                return exc.returncode
            if args.action == "doctor":
                print(f"Quality environment unavailable: {exc}", file=sys.stderr)
                return 1
            if args.autonomous:
                print(f"BLOCKED | {exc}", file=sys.stderr)
                return 2
            parser.error(str(exc))
    if not args.autonomous:
        start_dashboard()
    if args.autonomous:
        from forge_ci.maintenance import QualificationFailure, maintain

        try:
            return maintain(
                root,
                dry=args.dry_run,
                push=False if args.no_push or local_action else (True if args.push else None),
                local_action=local_action,
                plain=args.plain,
                profile=args.profile,
                no_cache_results=args.no_cache_results or args.force,
                live_tests=args.live_tests,
                workers=args.workers,
            )
        except QualificationFailure as exc:
            print(exc, file=sys.stderr)
            return exc.status
        except (OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            print(f"Maintenance failed | {exc}", file=sys.stderr)
            return 2
    if (
        args.evidence_repository is None
        and args.profile == "release"
        and args.action == "validate"
        and requested_action in {"validate", "quality"}
        and _config is None
        and _publication is None
        and not (_environment_checked or _candidate or _correction_scope or hosted_display())
        and not (args.push or args.sync or args.extra or args.cache or args.explain_plan)
        and not (args.advanced or args.fail_fast or args.verbose or args.no_fix)
    ):
        from forge_release.discovery import origin
        from forge_release.evidence import checkout

        try:
            repository = origin(root)
            checkout(root)
        except (ValueError, OSError, subprocess.SubprocessError):
            message = "FRESH | clean release repository identity unavailable"
            owner = active_report.get()
            if owner is None:
                print(message, flush=True)
            else:
                owner.maintenance(message)
        else:
            args.evidence_repository = repository
    if args.evidence_repository:
        from forge_release.evidence import qualify

        saved = sys.argv
        try:
            refresh = args.force or args.no_cache_results or args.clean or args.live_tests
            sys.argv = qualification_argv(root, args.workers, args.plain, force=refresh)
            if args.clean:
                sys.argv.append("--clean")
            if args.live_tests:
                sys.argv.append("--live-tests")
            return qualify(
                root,
                args.evidence_repository,
                lambda: main(_environment_checked=True),
                force=refresh,
                plain=args.plain,
            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            parser.error(str(exc))
        finally:
            sys.argv = saved
    if args.advanced and args.dry_run:
        from forge_ci.advanced_cli import main as advanced_main

        review_args = ["--repo", str(args.repo)]
        for rule in args.rule:
            review_args.extend(["--rule", rule])
        return advanced_main(review_args)
    if args.sync and not _correction_scope and _config is None:
        if args.action not in {"validate", "fix"}:
            parser.error("--sync requires validate or quality")
        try:
            synced_revision = synchronize(root)
            if not hosted:
                require_baseline(root)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            parser.error(f"Synchronization stopped: {exc}")
        print(f"Validating synchronized revision: {synced_revision}", flush=True)
    if forwarded and args.action in {"types", "types-fix"}:
        for item in forwarded:
            target = (root / item).resolve()
            if (
                not item
                or item.startswith("@")
                or Path(item).is_absolute()
                or not target.is_relative_to(root)
                or not (target.is_dir() or (target.is_file() and target.suffix in {".py", ".pyi"}))
            ):
                parser.error(
                    "Mypy targets must be Python files or directories inside the repository"
                )
    if args.action == "types-fix":
        if not forwarded or args.extra or args.include_existing:
            parser.error("types-fix requires explicit paths and no extras")
        android = is_termux()
        return fix_types(root, forwarded, push=args.push, android=android)
    if args.include_existing and not args.push:
        parser.error("--include-existing requires fix or validate with --push")
    if args.push and args.action == "validate":
        if (
            hosted
            or not args.include_existing
            or forwarded
            or args.extra
            or args.static_only
            or args.suite
        ):
            parser.error("Local validate --push requires --include-existing and all stages")
        original_args = sys.argv
        try:
            transaction = Publication(root, include_existing=True)
            transaction.capture()
            profile_name = "release" if args.profile == "release" else "full"
            sys.argv = ["forge-ci", "--repo", str(root), "validate", "--profile", profile_name]
            if args.workers:
                sys.argv.extend(["--workers", args.workers])
            if args.plain:
                sys.argv.append("--plain")
            result = main(_environment_checked=True)
            return result or transaction.finish()
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            parser.error(str(exc))
        finally:
            sys.argv = original_args
    if args.push and (args.action != "fix" or forwarded or args.extra or args.static_only):
        parser.error("--push requires fix without extra or forwarded arguments")

    correction_only = (
        args.action == "fix"
        and not args.push
        and _publication is None
        and "quality" not in arguments[:separator]
    )
    if correction_only and not _correction_scope and _config is None:
        original = None
        try:
            if not git_status(root) or resumable(root):
                original = identity(root)
        except (OSError, ValueError, subprocess.CalledProcessError):
            pass
        result = main(_correction_scope=True, _environment_checked=True)
        if original is not None:
            try:
                if identity(root) == original:
                    record_corrections(root)
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                print(f"Correction receipt unavailable: {exc}", file=sys.stderr)
        return result

    pip_command = [sys.executable, "-I", "-m", "forge_ci.pip_maintenance"]
    if args.action == "sync-tools":
        if args.extra:
            parser.error("--extra is only supported by setup")
        from forge_ci.verify_tools import sync_tools

        result = subprocess.call(pip_command, cwd=root) or sync_tools()
        if not result:
            print(f"Run forge-ci {setup_action(root)} to refresh the quality environment.")
        return result

    try:
        if _config is not None:
            config = _config
        else:
            config_path = root / "forge-ci.toml"
            if not config_path.exists() and args.action in {
                "doctor",
                "setup-tools",
                "create-env",
            }:
                config = {"schema_version": 1, "language": "python"}
            else:
                with config_path.open("rb") as stream:
                    config = tomllib.load(stream)
        config = dict(config)
        from forge_ci.consumer import hooks, python_validation_hooks
        from forge_ci_engine.source_scope import configured_scope, scope_report, scope_settings

        scope_settings(config.pop("scope", {}))
        consumer_settings = config.pop("consumer", {})
        validation_hooks = hooks(consumer_settings, "validate")
        configure_display(config, parser)
        if (
            _config is None
            and (os.getenv("FORGE_CI_DISPLAY") == "advanced" or args.explain_plan or args.advanced)
            and args.action not in {"setup", "setup-tools", "doctor"}
        ):
            print(scope_report(configured_scope(root)), flush=True)
        severity = config.pop("severity", {})
        try:
            levels = effective_severity(dict(config, severity=severity), args.profile)
        except ValueError as exc:
            parser.error(str(exc))
        warnings = warning_codes(levels)
        if args.cache == "preview" and config.get("language") != "python":
            parser.error("Cache preview requires a Python repository")
        python_targeted = targeted and config.get("language") == "python" and _config is None
        if python_targeted and (not args.changed_tests or args.action != "test"):
            parser.error("Native test options require a native repository")
        if args.push and config.get("language") in ("c", "cpp", "mixed"):
            try:
                config["consumer"] = consumer_settings
                return publish_native_corrections(
                    root, config, include_existing=args.include_existing
                )
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                parser.error(str(exc))
        native_language = config.get("language") in {"c", "cpp", "mixed"}
        if native_language and args.action in {"setup", "setup-tools", "doctor"}:
            from forge_ci.native_dependencies import prepare

            if args.action == "setup" and config["language"] != "mixed":
                parser.error("Native projects use forge-ci setup-tools")
            if prepare(config.get("native"), args.action, hosted=hosted):
                return 1
        if config.get("language") == "mixed":
            if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
                parser.error("Invalid mixed configuration schema")
            if args.action in {
                "check",
                "format",
                "fix",
                "types",
                "test",
                "build",
                "validate",
                "docs",
                "docs-build",
                "doctor",
            }:
                native_config = {
                    "schema_version": 1,
                    "profile": config.get("profile", "library"),
                    "language": "cpp",
                    "severity": severity,
                    "native": config.get("native"),
                }
                python_config = {key: value for key, value in config.items() if key != "native"}
                python_config["language"] = "python"
                python_config["severity"] = severity
                python_config["consumer"] = consumer_settings
                if targeted and args.action == "test":
                    return main(_config=native_config, _candidate=_candidate)
                # Explicit Python selections must not be forwarded to native tools.
                if forwarded or args.extra or args.suite:
                    return main(_config=python_config, _candidate=_candidate)
                native_settings = config.get("native")
                if (
                    args.action in {"docs", "docs-build"}
                    and isinstance(native_settings, dict)
                    and "documentation" not in native_settings
                ):
                    return main(_config=python_config, _candidate=_candidate)
                python_status = main(_config=python_config, _candidate=_candidate)
                if python_status == 130 or (python_status and args.fail_fast):
                    return python_status
                native_status = main(_config=native_config, _candidate=_candidate)
                if native_status == 130:
                    return 130
                return int(bool(python_status or native_status))
            config = {key: value for key, value in config.items() if key != "native"}
            config["language"] = "python"
        if config.get("language") in ("c", "cpp"):
            from forge_ci.capabilities import NATIVE
            from forge_ci.cpp_naming import validate as validate_cpp_naming
            from forge_ci.environment_health import host_readiness
            from forge_ci.native_adapter import format_sources
            from forge_ci.native_diagnostics import validate_native
            from forge_ci.native_docs import documentation
            from forge_ci.native_matrix import run, standalone
            from forge_ci.native_policy import parse_native_policy
            from forge_ci.native_tools import doctor as native_doctor

            native_policy = parse_native_policy(root, config, parser, workers=args.workers)
            roots, variants = native_policy.roots, native_policy.variants
            native_docs = native_policy.documentation
            mandatory = complete or hosted or _publication is not None

            def native_documentation() -> int:
                policy = native_docs or {"config": "Doxyfile"}
                scope = policy.get("profile", "development")
                return documentation(
                    root,
                    roots,
                    policy["config"],
                    severity,
                    profile="release" if args.profile == "release" else scope,
                    html=args.action == "docs-build",
                    cache=not (mandatory or args.force or args.no_cache_results or args.clean),
                )

            changed = args.changed_tests or bool(
                variants[0].get("testing", {}).get("incremental")
                and not (mandatory or filters or args.force or args.clean or args.no_cache_results)
            )
            skip_native = (
                args.static_only
                or args.skip_tests
                or (args.profile == "quick" and not (mandatory or targeted or changed))
            )
            if args.action not in NATIVE:
                parser.error("Native action is not implemented yet")
            if forwarded or args.extra or args.suite:
                parser.error("Native formatting does not accept additional options")
            try:
                if args.action == "cpp-naming":
                    if config["language"] != "cpp":
                        parser.error("cpp-naming requires a C++ project")
                    return validate_cpp_naming(root, roots)
                if args.action == "setup-tools":
                    if sys.prefix == sys.base_prefix:
                        parser.error("Activate a dedicated quality virtual environment first")
                    baseline_path(root, Path(sys.prefix)).unlink(missing_ok=True)
                    if subprocess.call(pip_command, cwd=root):
                        return 1
                    if host_readiness() or native_doctor(
                        config["language"], full=True, docs=native_docs is not None
                    ):
                        return 1
                    return subprocess.call(
                        [sys.executable, "-I", "-m", "forge_ci.environment_health", "--record"],
                        cwd=root,
                    )
                if args.action == "doctor":
                    if host_readiness():
                        return 1
                    return native_doctor(
                        config["language"], full=True, docs=native_docs is not None
                    )
                if args.action in {"docs", "docs-build"}:
                    code = native_documentation()
                    if code == DOCUMENTATION_WARNING:
                        print("WARN Native documentation")
                        return 0
                    return code
                if args.action == "validate" or (
                    args.action == "fix" and "quality" in arguments[:separator]
                ):
                    if host_readiness():
                        return 1
                    native_stages = []
                    if args.action == "fix":
                        native_stages.append(
                            (
                                "Native format corrections",
                                lambda: format_sources(root, roots, fix=True),
                            )
                        )
                    if config["language"] == "cpp":

                        def naming() -> int:
                            result = validate_cpp_naming(root, roots)
                            return warnings.get("C++ naming", 1) if result == 1 else result

                        native_stages.append(("C++ naming", naming))
                    native_stages.extend(
                        [
                            (
                                "Native formatting",
                                lambda: format_sources(
                                    root, roots, advisory="Native formatting" in warnings
                                ),
                            ),
                            (
                                "Native matrix",
                                lambda: run(
                                    root,
                                    roots,
                                    variants,
                                    "static" if skip_native else "validate",
                                    smart=not (
                                        complete
                                        or hosted
                                        or args.force
                                        or args.no_cache_results
                                        or args.clean
                                    ),
                                    clean=args.clean or mandatory,
                                    changed=changed,
                                    filters=filters,
                                    mandatory=mandatory,
                                ),
                            ),
                        ]
                    )
                    if native_docs is not None:
                        native_stages.append(
                            (
                                "Native documentation",
                                native_documentation,
                            )
                        )
                    for index, hook in enumerate(validation_hooks, 1):

                        def run_hook(command: list[str] = hook) -> int:
                            from forge_ci.native_diagnostics import run_logged

                            return run_logged(
                                subprocess.run, command, cwd=root, check=False
                            ).returncode

                        native_stages.append((f"Consumer check {index}", run_hook))
                    return validate_native(
                        root,
                        native_stages,
                        fail_fast=args.fail_fast,
                        plain=args.plain or args.verbose,
                        profile=args.profile,
                        skip_tests=skip_native,
                        expected_variants=len(variants),
                    )
                if args.action == "test":
                    return standalone(root, roots, variants, args, filters, hosted)
                if args.action in {"build", "types"}:
                    return run(root, roots, variants, args.action, clean=args.clean)
                code = format_sources(root, roots, fix=args.action != "check")
                if correction_only and not _candidate:
                    print("Corrections: incomplete" if code else "Corrections: retained")
                    print("Qualification: skipped (fix only)")
                return code
            except (
                TypeError,
                ValueError,
                OSError,
                subprocess.CalledProcessError,
            ) as exc:
                parser.error(str(exc))
        policy = parse_python_policy(
            root, config, parser, action=args.action, profile_name=args.profile, severity=severity
        )
        strict = policy.strict
        application = policy.application
        formatting = policy.formatting
        stages = policy.stages
        architecture = policy.architecture
        size = policy.size
        docs = policy.docs
        diagnostics = policy.diagnostics
        testing = policy.testing
        retention = policy.retention
        always_run = policy.always_run
        gui = policy.gui
        discovery = policy.discovery
        provisioning = policy.provisioning
        constraint_path = policy.constraint_path
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    android = is_termux()
    if args.extra and args.action != "setup":
        parser.error("--extra is only supported by setup")
    skip_package = args.profile == "quick" and not args.with_build and "build" in stages
    if args.with_build and "build" not in stages:
        parser.error("No configured Python build stage")
    verify_command = [sys.executable, "-I", "-m", "forge_ci.verify_tools"]
    if args.action == "build" or (
        args.action in {"validate", "fix", "setup", "setup-tools", "doctor"}
        and not skip_package
        and policy.requires_build
    ):
        verify_command.append("--require-build")
    from forge_ci_engine.incremental import MANIFEST, PytestRun, available

    tool_install = (
        [
            sys.executable,
            "-I",
            "-m",
            "forge_ci.provision",
            "--install-only",
            "--",
        ]
        if android
        else [sys.executable, "-m", "pip", "install"]
    )
    sync_command = [
        sys.executable,
        "-I",
        "-m",
        "forge_ci.verify_tools",
        "--sync-for-setup",
    ]
    revision_command = [sys.executable, "-I", "-m", "forge_ci.revisions"]
    if args.action == "doctor":
        plan = [verify_command, [sys.executable, "-I", "-m", "forge_ci.dependencies"]]
        plan.append([sys.executable, "-I", "-m", "forge_ci.environment_health"])
    elif args.action == "setup-tools":
        if sys.prefix == sys.base_prefix:
            parser.error("Activate a dedicated quality virtual environment first")
        plan = [sync_command, verify_command]
        if not android:
            plan.insert(
                0,
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "setuptools>=77",
                    "wheel",
                ],
            )
        # Tool setup must not implicitly install the consumer dependency graph.
        plan.append([sys.executable, "-I", "-m", "forge_ci.dependencies"])
    elif args.action == "setup":
        if application:
            parser.error("Application dependencies require the existing project setup")
        if sys.prefix == sys.base_prefix:
            parser.error("Activate a dedicated quality virtual environment first")
        from forge_ci.environment_health import current_install
        from forge_ci.revisions import declarations, setup_extras

        try:
            args.extra = list(setup_extras(root, [] if args.no_extras else args.extra or None))
            dependencies = declarations(root, tuple(args.extra))
        except (OSError, ValueError) as error:
            parser.error(str(error))
        print("Selected project extras: " + (", ".join(args.extra) or "base only"))
        extras = ",".join(args.extra)
        target = f".[{extras}]" if extras else "."
        if android:
            from forge_ci.provision import native_requirements

            install = [
                sys.executable,
                "-I",
                "-m",
                "forge_ci.provision",
                "--install-only",
            ]
            if constraint_path is not None:
                install.extend(["--constraints", str(constraint_path)])
            for name in native_requirements(dependencies):
                install.extend(["--native", name])
            install.append("--")
            if provisioning.get("termux_no_deps"):
                install.append("--no-deps")
        else:
            install = [sys.executable, "-m", "pip", "install"]
            if constraint_path is not None:
                install.extend(["-c", str(constraint_path)])
        selected_extras = [value for extra in args.extra for value in ("--extra", extra)]
        if not args.extra:
            selected_extras = ["--no-extras"]
        plan = []
        if args.force or not current_install(root, tuple(args.extra)):
            plan.extend(
                [
                    [*revision_command, "protect", *selected_extras],
                    [*install, "-e", target],
                    [*revision_command, "sync", *selected_extras],
                ]
            )
        plan.append([*revision_command, "check", *selected_extras])
        plan.append([sys.executable, "-I", "-m", "forge_ci.dependencies"])
        plan.insert(0, sync_command)
        plan.append(verify_command)
    elif args.action == "types-report":
        plan = [[sys.executable, "-I", "-m", "forge_ci.typing_report", "--root", str(root)]]
    elif args.action == "architecture":
        if not architecture:
            parser.error("Configure quality.architecture_checks first")
        plan = architecture
    elif args.action == "size":
        if not size:
            if config.get("quality", {}).get("module_size") == "disabled":
                print("SKIP Module size disabled by repository policy")
                return 0
            parser.error("Configure quality.module_root first")
        plan = size
    elif args.action in {"validate", "fix"}:
        plan = [[sys.executable, "-I", "-m", "forge_ci.dependencies"]] if strict else []
        ordered_stages = (
            sorted(stages, key=lambda stage: stage != "test")
            if args.action == "fix" and "quality" in arguments[:separator]
            else stages
        )
        if complete and "test" not in stages:
            parser.error("Complete validation requires a test stage")
        for stage in ordered_stages:
            if skip_package and stage == "build":
                continue
            if args.skip_tests and stage == "test":
                continue
            if args.static_only and stage in {"test", "build"}:
                continue
            if stage == "docs":
                plan.extend(docs)
            elif stage == "size":
                plan.extend(size)
            else:
                plan.extend(commands(stage, android=android))
        plan.extend(architecture)
        if (root / ".git").exists():
            whitespace = validator("forge_ci.whitespace")
            if "Git whitespace" in warnings:
                whitespace.append("--advisory")
            plan.append(whitespace)
        if args.action == "fix":
            corrections = commands("fix", android=android)
            if args.advanced:
                rules = args.rule or ["RET501", "TRY004", "TRY300", "TRY301", "SIM117"]
                advanced_command = [
                    sys.executable,
                    "-m",
                    "forge_ci.advanced_cli",
                    "--fix",
                ]
                for rule in rules:
                    advanced_command.extend(["--rule", rule])
                corrections.insert(
                    0,
                    [
                        "ruff",
                        "check",
                        "--fix",
                        "--fix-only",
                        "--no-unsafe-fixes",
                        "--select",
                        ",".join(rules),
                        ".",
                    ],
                )
                corrections.insert(0, advanced_command)
            if forwarded:
                for command in corrections:
                    command[-1:] = ["--", *forwarded]
            if args.push or _publication is not None or "quality" in arguments[:separator]:
                plan = corrections + plan
            else:
                plan = corrections
    else:
        plan = (
            docs
            if args.action in {"docs", "docs-build"}
            else commands(args.action, android=android)
        )
    if args.action in {"types", "validate", "fix"} and not (
        complete or hosted or args.push or _publication or args.force or args.no_cache_results
    ):
        for command in plan:
            if command[:3] == [sys.executable, "-m", "mypy"] and "--no-incremental" in command:
                command.remove("--no-incremental")
    if strict:
        for command in plan:
            if command[:2] == ["ruff", "check"]:
                command[2:2] = ["--extend-select", "E4,E7,E9,F,B,I"]
            if command[:2] in (["ruff", "check"], ["ruff", "format"]):
                command[2:2] = ["--line-length", "100"]
            if command[:3] == [sys.executable, "-m", "mypy"]:
                command.append("--strict")
    for command in plan:
        if command[:2] == ["ruff", "check"] and "--fix" not in command:
            command[2:2] = ["--no-fix", "--no-fix-only"]
    if forwarded and args.action != "fix":
        if args.action in {"test", "types"}:
            plan[0].extend(forwarded)
        else:
            for command in plan:
                command[-1:] = ["--", *forwarded]
    if args.action in {"validate", "fix"}:
        lint_plan: list[list[str]] = []
        for command in plan:
            if formatting == "disabled" and command[:2] == ["ruff", "format"]:
                if "--check" not in command:
                    print("Ruff formatting disabled by quality.formatting policy", file=sys.stderr)
                continue
            lint_plan.append(command)
            if (
                command[:2] == ["ruff", "check"]
                and "--fix" not in command
                and "--select" not in command
            ):
                lint_plan.append(mandatory_ruff(["."]))
        plan = lint_plan
    from forge_ci.ruff_scope import scoped_commands

    try:
        if any(command[0] == "ruff" for command in plan):
            plan = scoped_commands(
                root, plan, ruff_executable(), require_correction=args.action in {"fix", "format"}
            )
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(f"Cannot establish Ruff source scope: {exc}")
    observations: list[dict[str, Any]] = []
    observation: tuple[list[str], int] | None = None
    pytest_workers = 1
    for command in plan:
        if command[:3] == [sys.executable, "-m", "pytest"]:
            from forge_ci_engine.history import history
            from forge_ci_engine.parallel import schedule

            try:
                options, reason, observation = schedule(
                    root,
                    testing,
                    args.workers,
                    bool(
                        gui
                        or any(
                            flag not in ("-q", "-v", "-rs") and not flag.startswith("--junitxml=")
                            for flag in forwarded
                        )
                    ),
                    not (hosted or forwarded or gui or args.live_tests or args.changed_tests),
                    args.suite or "all",
                    discovery,
                )
            except ValueError as exc:
                parser.error(str(exc))
            pytest_workers = int(options[1]) if options else 1
            if complete or testing.get("parallel"):
                command[3:3] = ["-p", "forge_ci_engine.telemetry"]
                if complete and (root / "forge_ci_engine/telemetry.py").is_file():
                    command.insert(3, "--forge-require-native")
                if complete:
                    command.insert(3, "--forge-release-validation")
            observations.append(
                {
                    "stage": "pytest allocation",
                    "requested": args.workers or "auto",
                    "allocated": pytest_workers,
                    "reason": reason,
                }
            )
            command[3:3] = options
            print(
                f"Pytest: profile={args.profile} requested={args.workers or 'auto'} "
                f"allocated={pytest_workers} {reason}",
                flush=True,
            )
            selected_tests: list[str] = []
            if args.changed_tests:
                from forge_ci_engine.selection import changed_tests

                selected_tests, selection_reason = changed_tests(root)
                observation = None
                print(
                    "Development selection:",
                    selection_reason,
                    selected_tests or "full suite",
                )
                command.extend(selected_tests)
            if not selected_tests and (args.suite or (discovery == "colocated" and not forwarded)):
                suites = discover(root, args.suite or "all")
                if not suites:
                    parser.error("No colocated test suites found")
                command.extend(suites)
            if testing.get("verbose"):
                command[3:3] = ["-vv"]
            if testing.get("faulthandler_timeout"):
                command[3:3] = [
                    "-o",
                    f"faulthandler_timeout={testing['faulthandler_timeout']}",
                ]
    environment = activated_environment(Path(sys.executable))
    environment.pop("FORGE_STAGE_STREAM", None)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    environment["FORGE_CLIPBOARD_DISABLED"] = "1"
    if android:
        for variable in THREAD_LIMITS:
            environment.setdefault(variable, "1")
    if strict and args.action in {"validate", "fix"} and not correction_only:
        plan.insert(0, verify_command)
        dependency = [sys.executable, "-I", "-m", "forge_ci.dependencies"]
        plan.remove(dependency)
        plan.insert(1, dependency)
        if hosted:
            plan.insert(2, [sys.executable, "-I", "-m", "forge_ci.environment_health"])
    if strict and args.action in {
        "check",
        "format",
        "types",
        "types-report",
        "test",
        "build",
        "docs",
        "docs-build",
        "size",
        "architecture",
    }:
        preflight_plan = [
            verify_command,
            [sys.executable, "-I", "-m", "forge_ci.dependencies"],
        ]
        if hosted:
            preflight_plan.append([sys.executable, "-I", "-m", "forge_ci.environment_health"])
        plan[:0] = preflight_plan
    if not correction_only and args.action in {
        "validate",
        "fix",
        "check",
        "types",
        "test",
        "build",
        "doctor",
    }:
        from forge_core.qualification import provisioned_extras

        try:
            selection = provisioned_extras(root) if not hosted else None
        except (ValueError, OSError) as error:
            parser.error(str(error))
        options = [arg for extra in selection or () for arg in ("--extra", extra)]
        if selection == ():
            options.append("--no-extras")
        plan.insert(0, [*revision_command, "check", *options])
    if args.action in {"setup-tools", "setup"}:
        from forge_ci.provision import tool_requirements
        from forge_ci.verify_tools import missing_requirements

        pins = tool_requirements(testing, build=policy.requires_build)
        if missing := missing_requirements(pins):
            plan.insert(plan.index(sync_command) + 1, [*tool_install, *missing])
        for pin in pins:
            verify_command.extend(["--require", pin])
        baseline_path(root, Path(sys.prefix)).unlink(missing_ok=True)
        plan.insert(0, pip_command)
        record_args = ["--project", *selected_extras] if args.action == "setup" else []
        plan.append(
            [sys.executable, "-I", "-m", "forge_ci.environment_health", "--record", *record_args]
        )
    if args.action in {"validate", "fix"} and not correction_only:
        plan.extend(python_validation_hooks(root, architecture, validation_hooks))
    publication = _publication
    if args.push:
        try:
            publication = Publication(root, include_existing=args.include_existing)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            early_message = f"Publication stopped: {exc}\n".encode()
            with tempfile.TemporaryFile() as early:
                early.write(early_message)
                record(
                    root,
                    "python",
                    [("Publication", "FAIL", 0.0, 1)],
                    1,
                    early,
                    [("Publication", 0, len(early_message))],
                    repr(arguments),
                )
            try:
                retained = DiagnosticStore(root)
                retained.append(early_message)
                if diagnostics.get("clipboard_on_failure", True):
                    submit(early_message, copy)
            except (OSError, sqlite3.Error, subprocess.CalledProcessError):
                print("Diagnostic storage unavailable", file=sys.stderr)
            parser.error(str(exc))
    cache = None
    if args.action in {"validate", "types", "test"} and not (
        complete
        or args.force
        or args.no_cache_results
        or hosted
        or forwarded
        or args.changed_tests
        or publication is not None
    ):
        cache = StageCache(root, environment)

    if args.cache == "preview":
        if cache is None or gui is not None:
            parser.error("Stage cache unavailable for this configuration")
        for candidate in plan:
            if candidate[:3] == [sys.executable, "-m", "pytest"]:
                preview_key = cache.key(candidate, testing.get("local_timeout", 0), entries={})
                if preview_key is None:
                    parser.error("Cannot fingerprint working tree")
                enabled = (
                    available()
                    and testing.get("incremental", True)
                    and not environment.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD")
                )
                stored = (cache.directory / MANIFEST).is_file()
                decision = (
                    "dependency selection at collection" if enabled and stored else "fresh suite"
                )
                print(f"pytest preview {preview_key[:12]}: {decision} (no tests run)")
                print(
                    " ".join(f"{category}={value[:12]}" for category, value in cache.parts.items())
                )
                return 0
        parser.error("No pytest stage to preview")
    status = 0
    before = revision(root)
    results: list[tuple[str, str, float, int | None]] = []
    if skip_package:
        results.append(("Package build", "SKIP", 0.0, None))
    if args.skip_tests:
        results.append(("pytest", "SKIP", 0.0, None))
    blocked = False
    labeled: list[tuple[str, int, int]] = []
    clipboard = diagnostics.get("clipboard_on_failure", True)
    from forge_ci.pytest_events import EVENTS_PATH, failure_details

    with ExitStack() as stack:
        events = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "events.jsonl"
        log: IO[bytes]
        log_path: str | None = None
        if diagnostics.get("persist_logs", True):
            state_home = os.environ.get("XDG_STATE_HOME")
            if state_home:
                directory = Path(state_home) / "forge-ci"
            else:
                directory = Path(tempfile.gettempdir()) / "forge-ci"
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            if retention:
                cutoff = time.time() - retention * 86400
                for previous in directory.glob("quality-*.log"):
                    try:
                        if (
                            not previous.is_symlink()
                            and previous.is_file()
                            and previous.stat().st_mtime < cutoff
                        ):
                            previous.unlink()
                    except OSError as exc:
                        print(f"Log retention warning: {exc}", file=sys.stderr)
            named_log = stack.enter_context(
                tempfile.NamedTemporaryFile(
                    dir=directory, prefix="quality-", suffix=".log", delete=False
                )
            )
            log_path = named_log.name
            log = named_log.file
        else:
            log = stack.enter_context(tempfile.TemporaryFile())
        renderer = LiveReport(
            plain=args.plain or args.verbose or args.live_tests or hosted,
            stages=[stage_name(command) for command in plan],
            title=f"{root.name} | {args.action}",
            provisioning=args.action in {"setup", "setup-tools"},
        )
        stack.callback(renderer.close)
        for command in plan:
            name = stage_name(command)
            if blocked:
                results.append((name, "NOT EVALUATED", 0.0, None))
                renderer.stage(StageEvent(name, "NOT EVALUATED"))
                continue
            stage_start = log.tell()
            if (
                publication is not None
                and publication.corrected is None
                and not (
                    prerequisite(command, args.action)
                    or "--fix" in command
                    or command[:2] == ["ruff", "format"]
                    and "--check" not in command
                )
            ):
                try:
                    publication.capture()
                except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                    message = f"Publication stopped: {exc}"
                    print(message, file=sys.stderr)
                    log.write((message + "\n").encode())
                    status = 1
                    blocked = True
                    labeled.append(("Publication snapshot", stage_start, log.tell()))
                    results.append(("Publication snapshot", "FAIL", 0.0, 1))
                    results.append((name, "NOT EVALUATED", 0.0, None))
                    continue
            executable_command = (
                [ruff_executable(), *command[1:]] if command[0] == "ruff" else command
            )
            renderer.stage(StageEvent(name, "RUN"))
            deadline = 0
            if command[:3] == [sys.executable, "-m", "pytest"]:
                mandatory = hosted or complete or publication is not None
                deadline = testing.get("timeout" if mandatory else "local_timeout", 0)
            cache_stage = (
                command[2] if len(command) >= 3 and command[:2] == [sys.executable, "-m"] else ""
            )
            if cache_stage == "mypy":
                executable_command = [
                    sys.executable,
                    "-I",
                    "-m",
                    "forge_ci.mypy_scope",
                    *command[3:],
                ]
            cache_command = executable_command.copy()
            cache_key = None
            if cache is not None and cache_stage == "mypy":
                lookup_started = time.monotonic()
                cache_key = cache.key(cache_command, deadline)
                if args.explain_plan:
                    explanation = (
                        "snapshot ready"
                        if cache_key
                        else "unsafe or unavailable working-tree inputs"
                    )
                    print(
                        f"{cache_stage}: {explanation} ({time.monotonic() - lookup_started:.3f}s)"
                    )
                completed_at = cache.lookup(cache_stage, cache_key) if cache_key else None
                invalidation = None if completed_at else cache.explain(cache_stage)
                decision = "hit" if completed_at is not None else "miss" if cache_key else "bypass"
                renderer.activity_owner().work.cache = f"{cache_stage} cache {decision}"
                observations.append(
                    {
                        "stage": cache_stage,
                        "lookup_seconds": time.monotonic() - lookup_started,
                        "hit": completed_at is not None,
                        "decision": decision,
                        "invalidation": invalidation,
                    }
                )
                if cache_key is not None:
                    if args.explain_plan and completed_at is None:
                        print(
                            f"{cache_stage}: no valid evidence for {cache_key[:12]} ({invalidation})"
                        )
                    if completed_at is not None:
                        message = f"CACHED PASS {name} (completed {completed_at})"
                        renderer.output((message + "\n").encode())
                        log.write((message + "\n").encode())
                        log.flush()
                        results.append((name, "CACHED PASS", 0.0, 0))
                        renderer.stage(StageEvent(name, "CACHED PASS"))
                        continue
            live_tests = (
                args.live_tests
                and not args.plain
                and not args.verbose
                and not hosted
                and sys.stdout.isatty()
                and os.environ.get("TERM") != "dumb"
                and cache_stage == "pytest"
                and active_report.get() is None
            )
            pytest_run = None
            stage_environment = environment
            if cache_stage == "pytest":
                executable_command = executable_command.copy()
                stage_environment = environment.copy()
                limit_nested(stage_environment, pytest_workers, pytest=True)
                stage_environment["FORGE_PYTEST_REQUESTED"] = args.workers or "auto"
                stage_environment["FORGE_PYTEST_PROFILE"] = args.profile or args.action
                pytest_run = PytestRun(
                    StageCache(root, environment.copy()), events, cache_command, deadline
                )
                incremental = testing.get("incremental", True) and not (
                    complete
                    or args.force
                    or args.no_cache_results
                    or hosted
                    or forwarded
                    or args.changed_tests
                    or publication is not None
                    or args.push
                    or args.suite
                    or gui is not None
                    or args.live_tests
                )
                pytest_run.prepare(executable_command, stage_environment, incremental, always_run)
                if pytest_run.key:
                    observation = None
                events.unlink(missing_ok=True)
                stage_environment[EVENTS_PATH] = str(events)
                executable_command[3:3] = [
                    "-p",
                    "forge_ci.pytest_scope",
                    "-p",
                    "forge_ci.pytest_events",
                    "-p",
                    "forge_ci_engine.testmon_adapter",
                ]
            if cache_stage == "pytest" and (
                live_tests
                or renderer.live is not None
                or renderer.forward_progress
                or os.getenv("FORGE_STAGE_STREAM") == "1"
            ):
                executable_command[3:3] = ["-p", "forge_ci.pytest_live"]
                if not live_tests:
                    stage_environment = dict(stage_environment, FORGE_PYTEST_WORKERS="1")
            if live_tests:
                executable_command = [
                    *executable_command[:3],
                    "-vv",
                    "--color=no",
                    *executable_command[3:],
                ]
            heading = "+ " + " ".join(executable_command)
            renderer.output((command_summary(heading) + "\n").encode())
            log.write((heading + "\n").encode())
            log.flush()
            started = time.monotonic()
            try:
                test_gui = gui if command[:3] == [sys.executable, "-m", "pytest"] else None
                if test_gui is not None:
                    message = test_gui.description()
                    print(message, flush=True)
                    log.write((message + "\n").encode())
                    log.flush()
                with (
                    display_environment(
                        test_gui, stage_environment, android=android
                    ) as test_environment,
                    subprocess.Popen(
                        executable_command,
                        cwd=root,
                        env=test_environment,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        start_new_session=os.name == "posix",
                    ) as process,
                ):
                    assert process.stdout is not None
                    expired = threading.Event()

                    def terminate_test(
                        child: subprocess.Popen[bytes], timed_out: threading.Event
                    ) -> None:
                        try:
                            if os.name == "posix":
                                os.killpg(child.pid, signal.SIGKILL)
                            elif child.poll() is None:
                                child.kill()
                            else:
                                return
                            timed_out.set()
                        except ProcessLookupError:
                            pass

                    from forge_core.monitor import StageMonitor

                    monitor = StageMonitor(
                        process.pid,
                        emit=renderer.performance_sink(),
                    )
                    if monitor:
                        monitor.start()
                    timer = threading.Timer(deadline, terminate_test, args=(process, expired))
                    if deadline:
                        timer.start()
                    try:
                        if live_tests:
                            display_test_output(process.stdout, log)
                        else:
                            while chunk := os.read(process.stdout.fileno(), 65536):
                                log.write(chunk)
                                log.flush()
                                renderer.output(chunk)
                        result = process.wait()
                    except KeyboardInterrupt:
                        timer.cancel()
                        try:
                            renderer.cancel()
                            message = "Cancelling validation..."
                            renderer.output((message + "\n").encode())
                            log.write((message + "\n").encode())
                            log.flush()
                        finally:
                            cancel_process(process)
                        if args.action in {"setup", "setup-tools"} and os.name == "posix":
                            # Retain shutdown diagnostics without waiting on inherited pipes.
                            try:
                                fd = process.stdout.fileno()
                                os.set_blocking(fd, False)
                                while chunk := os.read(fd, 65536):
                                    log.write(chunk)
                            except BlockingIOError:
                                pass
                            except OSError as exc:
                                print(f"Shutdown log unavailable: {exc}", file=sys.stderr)
                        raise
                    except BaseException:
                        if process.poll() is None:
                            if os.name == "posix":
                                os.killpg(process.pid, signal.SIGKILL)
                            else:
                                process.kill()
                        raise
                    finally:
                        timer.cancel()
                        if deadline:
                            timer.join()
                        if monitor:
                            summary = monitor.finish()
                            if summary:
                                renderer.performance(summary)
                                log.write((summary + "\n").encode())
                    elapsed = time.monotonic() - started
                    outcome = f"signal {-result}" if result < 0 else f"exit {result}"
                    message = f"Stage completed: {outcome} ({elapsed:.2f}s)"
                    renderer.output((message + "\n").encode())
                    log.write((message + "\n").encode())
                    log.flush()
                    if expired.is_set():
                        message = f"Pytest exceeded {deadline} seconds\n"
                        print(message, end="", file=sys.stderr)
                        log.write(message.encode())
                    outcome = (
                        stage_outcome(command, result, warnings=warnings)
                        if args.action in {"validate", "fix", "docs", "docs-build"}
                        else ("FAIL" if result else "PASS")
                    )
                    if (
                        result == 3
                        and "forge_ci.module_size" in command
                        and "--advisory" in command
                    ):
                        outcome = "WARN"
                    if expired.is_set():
                        name = f"{name} timed out after {deadline}s"
                        outcome = "FAIL"
                    if outcome == "FAIL" and cache_stage == "pytest":
                        timeout_seconds = deadline if expired.is_set() else None
                        for detail in failure_details(events, timed_out_after=timeout_seconds):
                            renderer.output((detail + "\n").encode())
                            log.write((detail + "\n").encode())
                    if outcome == "PASS" and cache is not None and cache_key is not None:
                        before_parts = cache.parts
                        if cache.key(cache_command, deadline) != cache_key:
                            changed_parts = ", ".join(
                                k for k, v in before_parts.items() if cache.parts.get(k) != v
                            )
                            cache_note = (
                                f"not saved, inputs changed or unavailable: {changed_parts}"
                            )
                        elif cache.record(cache_stage, cache_key):
                            cache_note = f"saved success for {cache_key[:12]}"
                        else:
                            cache_note = "not saved, cache write failed"
                        if args.explain_plan:
                            print(f"{cache_stage}: {cache_note}", flush=True)
                    if outcome == "PASS" and cache_stage == "pytest" and observation:
                        history(root, *observation, elapsed=elapsed)
                    failed = outcome == "FAIL"
                    results.append((name, outcome, elapsed, result))
                    if failed:
                        status = 1
                        blocked = args.fail_fast or prerequisite(command, args.action)
            except KeyboardInterrupt:
                status = 130
                blocked = True
                results.append((name, "CANCELLED", time.monotonic() - started, 130))
                log.write(b"Validation cancelled by user.\n")
                log.flush()
            except OSError as exc:
                message = str(exc)
                print(message, file=sys.stderr)
                log.write((message + "\n").encode())
                log.flush()
                status = 1
                results.append((name, "FAIL", time.monotonic() - started, 127))
                blocked = args.fail_fast or prerequisite(command, args.action)
            if pytest_run is not None:
                pytest_summary = pytest_run.finish(
                    results[-1][1] == "PASS" and results[-1][3] == 0, results[-1][2]
                )
                observations.append(pytest_run.statistics)
                renderer.output((pytest_summary + "\n").encode())
                log.write((pytest_summary + "\n").encode())
                log.flush()
            renderer.stage(StageEvent(name, results[-1][1], results[-1][2]))
            if (
                results[-1][1] in {"WARN", "FAIL", "CANCELLED"}
                or "forge_ci.advanced_cli" in command
            ):
                labeled.append((name, stage_start, log.tell()))
        was_live = renderer.live is not None
        renderer.close()
        if publication is not None and not status and _publication is None:
            stage_start = log.tell()
            try:
                status = publication.finish()
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                message = f"Publication stopped: {exc}. Inspect git status before retrying."
                print(message, file=sys.stderr)
                log.write((message + "\n").encode())
                status = 1
            results.append(("Publication", "FAIL" if status else "PASS", 0.0, status))
            if status:
                labeled.append(("Publication", stage_start, log.tell()))
        status = record(
            root,
            "python",
            results,
            status,
            log,
            labeled,
            repr(arguments),
            before,
            args.profile,
            performance=renderer.performance_records,
            elapsed=renderer.duration(),
            observations=observations,
        )
        summary_text = validation_summary(
            results,
            status,
            fix_only=correction_only,
            candidate=_candidate,
            elapsed=renderer.duration(),
            observations=observations,
        )
        summary_text += performance_line(renderer.performance_records)
        detailed = bool(status or any(row[1] == "WARN" for row in results) or args.advanced)
        if not (was_live and detailed):
            print(summary_text, flush=True)
        log.write((summary_text + "\n").encode())
        log.flush()
        if detailed or args.action in {"validate", "fix", "test"}:
            focus = diagnostic_ranges(results, labeled) if detailed else []
            diagnostic_report = quality_report(root, log, focus, summary_text, log_path)
            if was_live and detailed:
                preview = bounded_report(diagnostic_report)
                print(preview.decode("utf-8", errors="replace"), flush=True)
            try:
                DiagnosticStore(root).append(diagnostic_report)
            except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
                print(f"Diagnostic storage unavailable: {exc}", file=sys.stderr)
            if clipboard:
                submit(diagnostic_report, copy)
        if log_path is not None:
            if not (was_live and detailed):
                print(f"Diagnostic log: {log_path}", flush=True)
            print(
                f"\nforge-clipboard --last\nforge-clipboard --full < {shlex.quote(log_path)}",
                flush=True,
            )
    return status


def publish_native_corrections(
    root: Path, config: dict[str, Any], *, include_existing: bool
) -> int:
    """Publish corrections after all language gates pass."""
    from forge_ci.native_publication import publish_native_corrections as publish

    return publish(root, config, include_existing=include_existing, run=main)
