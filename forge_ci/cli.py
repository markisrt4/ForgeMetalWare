"""Run shared Python quality gates in an existing project environment."""

from __future__ import annotations

import os
import re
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
    MANDATORY_RUFF_RULES,
    prerequisite,
    stage_name,
    stage_outcome,
    validation_summary,
)
from forge_ci.cli_arguments import quality_parser
from forge_ci.clipboard import copy, quality_report
from forge_ci.clipboard_session import session, submit
from forge_ci.environment import (
    activated_environment,
    in_host_runtime,
    is_termux,
    provision,
    ruff_executable,
    selected_python,
)
from forge_ci.github_tools import main as github_main
from forge_ci.gui_display import GuiConfig, display_environment
from forge_ci.live_output import display_test_output
from forge_ci.policy import (
    DEFAULT_FAULTHANDLER_TIMEOUT,
    DEFAULT_LOG_RETENTION,
    DEFAULT_MODULE_LIMIT,
    DEFAULT_TEST_TIMEOUT,
    MANDATORY_STAGES,
    POLICY_VERSION,
    TOOL_VERSIONS,
    missing_stages,
)
from forge_ci.publish import Publication, identity, record_corrections, resumable
from forge_ci.publish import status as git_status
from forge_ci.python_adapter import commands
from forge_ci.stage_cache import StageCache
from forge_ci.static_commands import markdown, mermaid, validator
from forge_ci.synchronize import synchronize
from forge_ci.test_discovery import discover
from forge_ci.types_fix import fix_types
from forge_core.diagnostic_store import DiagnosticStore
from forge_core.executions import record
from forge_core.live_report import LiveReport, StageEvent
from forge_core.process_control import cancel_process


def main(
    *,
    _config: dict[str, Any] | None = None,
    _publication: Publication | None = None,
    _correction_scope: bool = False,
) -> int:
    """Execute quality gates with one automatic clipboard delivery."""
    previous_display = os.environ.get("FORGE_CI_DISPLAY")
    try:
        with session():
            return _main(
                _config=_config,
                _publication=_publication,
                _correction_scope=_correction_scope,
            )
    finally:
        if previous_display is None:
            os.environ.pop("FORGE_CI_DISPLAY", None)
        else:
            os.environ["FORGE_CI_DISPLAY"] = previous_display


def _main(
    *,
    _config: dict[str, Any] | None = None,
    _publication: Publication | None = None,
    _correction_scope: bool = False,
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
                )
        finally:
            sys.argv = original_args
    action_index = 2 if arguments[:1] == ["--repo"] else 0
    if arguments[action_index : action_index + 1] in (["consumer"], ["consumer-setup"]):
        from forge_ci import consumer

        root = Path(arguments[1]).resolve() if action_index else Path.cwd()
        if arguments[action_index] == "consumer-setup":
            return consumer.setup(root)
        return consumer.main(root, arguments[action_index + 1 :])
    if arguments[action_index : action_index + 1] == ["metrics"]:
        from forge_ci.metrics import main as metrics_main

        root = Path(arguments[1]).resolve() if action_index else Path.cwd()
        return metrics_main(root, arguments[action_index + 1 :])
    if arguments[action_index : action_index + 1] in (["repositories"], ["onboard"]):
        from forge_ci.onboarding import main as onboarding_main

        root = Path(arguments[1]).resolve() if action_index else Path.cwd()
        return onboarding_main(arguments[action_index:], root=root)
    if arguments[action_index : action_index + 1] == ["dependencies"]:
        from forge_ci.revisions import main as revisions_main

        root = Path(arguments[1]).resolve() if action_index else Path.cwd()
        return revisions_main(arguments[action_index + 1 :], root=root)
    if arguments[action_index : action_index + 1] == ["report"]:
        from forge_ci.run_report import main as report_main

        return report_main(arguments[action_index + 1 :])
    if arguments[action_index : action_index + 1] in (
        ["open-pr"],
        ["pr"],
        ["watch-ci"],
        ["ci-logs"],
    ):
        return github_main(arguments)
    parser = quality_parser()
    arguments = sys.argv[1:]
    separator = arguments.index("--") if "--" in arguments else len(arguments)
    args = parser.parse_args(arguments[:separator])
    if args.display is not None:
        os.environ["FORGE_CI_DISPLAY"] = args.display
    forwarded = arguments[separator + 1 :]
    if args.advanced and args.dry_run:
        if args.action != "fix" or args.push or args.sync or forwarded or args.extra:
            parser.error("Advanced dry run requires standalone fix without publication")
        from forge_ci.advanced_cli import main as advanced_main

        review_args = ["--repo", str(args.repo)]
        for rule in args.rule:
            review_args.extend(["--rule", rule])
        return advanced_main(review_args)
    if args.advanced and (args.action != "fix" or forwarded or args.extra):
        parser.error("--advanced requires fix without forwarded arguments or extras")
    if not args.advanced and (args.dry_run or args.rule):
        parser.error("--dry-run and --rule require fix --advanced")
    hosted = any(
        os.environ.get(key, "").lower() in {"1", "true"} for key in ("CI", "GITHUB_ACTIONS")
    )
    if args.changed_tests and (
        args.action != "test" or hosted or args.suite or forwarded or args.push
    ):
        parser.error("--changed-tests requires standalone local test without other selections")
    if args.check and args.action != "quality":
        parser.error("--check requires quality")
    if args.check and args.push:
        parser.error("--check cannot be combined with --push")
    if args.action == "static":
        args.action = "validate"
        args.static_only = True
    elif args.action == "quality":
        if hosted and args.push:
            parser.error("Hosted quality publication requires the explicit correction path")
        args.action = "validate" if args.check or hosted else "fix"
    if args.profile == "quick" and args.action == "fix" and "quality" not in arguments[:separator]:
        parser.error("Quick requires validate or quality")
    if args.with_build and (args.profile != "quick" or args.static_only):
        parser.error("--with-build requires Quick validation without --static-only")
    complete = args.profile in {"full", "release"}
    if args.profile != "smart" and args.action not in {"validate", "fix"}:
        parser.error("Profiles require validate or quality")
    if complete and (
        args.static_only or forwarded or (args.action == "fix" and "quality" not in arguments)
    ):
        parser.error("Complete profiles require comprehensive validation")
    if args.skip_tests or args.profile == "quick":
        if (
            args.action not in {"validate", "fix"}
            or hosted
            or args.push
            or complete
            or _publication
        ):
            parser.error("Skipping tests requires local development validation")
        if args.skip_tests:
            print("SKIP unit tests: development only, not certification")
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
    if _config is None and args.action not in {"init", "create-env"}:
        try:
            interpreter = selected_python(root)
            if interpreter is None and in_host_runtime():
                parser.error(
                    "No repository quality environment; run the repository bootstrap first."
                )
            if interpreter is not None and interpreter != Path(sys.executable):
                environment = activated_environment(interpreter)
                print(f"Quality interpreter: {interpreter}", flush=True)
                return subprocess.call(
                    [str(interpreter), "-I", "-m", "forge_ci", *arguments],
                    env=environment,
                )
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.sync and not _correction_scope:
        if args.action not in {"validate", "fix"}:
            parser.error("--sync requires validate or quality")
        try:
            revision = synchronize(root)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            parser.error(f"Synchronization stopped: {exc}")
        print(f"Validating synchronized revision: {revision}", flush=True)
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
            result = main()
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
        result = main(_correction_scope=True)
        if original is not None:
            try:
                if identity(root) == original:
                    record_corrections(root)
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                print(f"Correction receipt unavailable: {exc}", file=sys.stderr)
        return result

    if args.action == "sync-tools":
        if args.extra:
            parser.error("--extra is only supported by setup")
        from forge_ci.verify_tools import sync_tools

        return sync_tools()

    if args.action == "init":
        if args.extra or not (root / "pyproject.toml").is_file():
            parser.error("init requires a Python project and no dependency extras")
        try:
            with (root / "forge-ci.toml").open("x", encoding="utf-8") as stream:
                stream.write('schema_version = 1\nlanguage = "python"\n')
        except OSError as exc:
            parser.error(str(exc))
        return 0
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
        from forge_ci.consumer import hooks

        consumer_settings = config.pop("consumer", {})
        checks = hooks(consumer_settings, "validate")
        display = config.pop("display", {})
        if (
            not isinstance(display, dict)
            or display.keys() - {"mode"}
            or display.get("mode", "standard") not in ("standard", "advanced")
        ):
            parser.error("Display configuration requires mode standard or advanced")
        if "mode" in display:
            os.environ.setdefault("FORGE_CI_DISPLAY", display["mode"])
        if args.cache == "preview" and config.get("language") != "python":
            parser.error("Cache preview requires a Python repository")
        if args.changed_tests and config.get("language") != "python":
            parser.error("--changed-tests requires a Python repository")
        if args.push and config.get("language") in ("c", "cpp", "mixed"):
            try:
                config["consumer"] = consumer_settings
                return publish_native_corrections(
                    root, config, include_existing=args.include_existing
                )
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                parser.error(str(exc))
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
                    "language": "cpp",
                    "native": config.get("native"),
                }
                python_config = {key: value for key, value in config.items() if key != "native"}
                python_config["language"] = "python"
                python_config["consumer"] = consumer_settings
                # Explicit Python selections must not be forwarded to native tools.
                if forwarded or args.extra or args.suite:
                    return main(_config=python_config)
                native_settings = config.get("native")
                if (
                    args.action in {"docs", "docs-build"}
                    and isinstance(native_settings, dict)
                    and "documentation" not in native_settings
                ):
                    return main(_config=python_config)
                python_status = main(_config=python_config)
                if python_status == 130 or (python_status and args.fail_fast):
                    return python_status
                native_status = main(_config=native_config)
                if native_status == 130:
                    return 130
                return int(bool(python_status or native_status))
            config = {key: value for key, value in config.items() if key != "native"}
            config["language"] = "python"
        if config.get("language") in ("c", "cpp"):
            from forge_ci.cpp_naming import validate as validate_cpp_naming
            from forge_ci.environment_health import host_readiness
            from forge_ci.native_adapter import format_sources
            from forge_ci.native_diagnostics import validate_native
            from forge_ci.native_docs import documentation
            from forge_ci.native_matrix import expand, run
            from forge_ci.native_tools import doctor as native_doctor

            if (
                type(config.get("schema_version")) is not int
                or config["schema_version"] != 1
                or config.keys() - {"schema_version", "language", "native"}
            ):
                parser.error("Invalid native configuration schema")
            native = config.get("native")
            if (
                not isinstance(native, dict)
                or "source_roots" not in native
                or native.keys() - {"source_roots", "build", "matrix", "documentation"}
            ):
                parser.error("Native configuration requires source_roots")
            roots = native["source_roots"]
            if not isinstance(roots, list) or any(not isinstance(item, str) for item in roots):
                parser.error("Native source_roots must be a list of paths")
            if args.action not in {
                "check",
                "format",
                "fix",
                "doctor",
                "docs",
                "docs-build",
                "build",
                "types",
                "test",
                "validate",
                "cpp-naming",
            }:
                parser.error("Native action is not implemented yet")
            if forwarded or args.extra or args.suite:
                parser.error("Native formatting does not accept additional options")
            try:
                if args.action == "cpp-naming":
                    if config["language"] != "cpp":
                        parser.error("cpp-naming requires a C++ project")
                    return validate_cpp_naming(root, roots)
                settings = native.get("build", {})
                if not isinstance(settings, dict):
                    parser.error("Native build settings must be a table")
                if args.workers not in (None, "auto"):
                    if not args.workers.isdecimal() or int(args.workers) < 1:
                        parser.error("workers must be auto or a positive integer")
                    settings = {
                        **settings,
                        "jobs": min(settings.get("jobs", int(args.workers)), int(args.workers)),
                    }
                matrix = native.get("matrix")
                if matrix is not None and not isinstance(matrix, dict):
                    parser.error("Native matrix must be a table")
                variants = expand(root, settings, matrix) if matrix is not None else [settings]
                native_docs = native.get("documentation")
                if native_docs is not None and (
                    not isinstance(native_docs, dict)
                    or native_docs.keys() != {"config"}
                    or not isinstance(native_docs["config"], str)
                ):
                    parser.error("Native documentation requires a config path")
                if args.action == "doctor":
                    if host_readiness():
                        return 1
                    return native_doctor(
                        config["language"], full=True, docs=native_docs is not None
                    )
                if args.action in {"docs", "docs-build"}:
                    return documentation(
                        root,
                        roots,
                        native_docs["config"] if native_docs is not None else "Doxyfile",
                    )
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
                        native_stages.append(
                            ("C++ naming", lambda: validate_cpp_naming(root, roots))
                        )
                    native_stages.extend(
                        [
                            ("Native formatting", lambda: format_sources(root, roots)),
                            (
                                "Native matrix",
                                lambda: run(
                                    root,
                                    roots,
                                    variants,
                                    "static"
                                    if args.static_only
                                    or args.skip_tests
                                    or args.profile == "quick"
                                    else "validate",
                                    smart=not (
                                        complete
                                        or hosted
                                        or args.force
                                        or args.no_cache_results
                                        or args.clean
                                    ),
                                    clean=args.clean or complete or hosted,
                                ),
                            ),
                        ]
                    )
                    if native_docs is not None:
                        native_stages.append(
                            (
                                "Native documentation",
                                lambda: documentation(root, roots, native_docs["config"]),
                            )
                        )
                    for index, hook in enumerate(checks, 1):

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
                    )
                if args.action in {"build", "types", "test"}:
                    return run(root, roots, variants, args.action, clean=args.clean)
                return format_sources(root, roots, fix=args.action != "check")
            except (
                TypeError,
                ValueError,
                OSError,
                subprocess.CalledProcessError,
            ) as exc:
                parser.error(str(exc))
        if (
            type(config.get("schema_version")) is not int
            or config["schema_version"] != 1
            or config.get("language") != "python"
            or config.keys()
            - {
                "schema_version",
                "language",
                "doxygen_root",
                "consumer",
                "documentation",
                "environment",
                "testing",
                "diagnostics",
                "quality",
                "policy_version",
                "profile",
            }
        ):
            parser.error("Invalid Python configuration schema")
        policy_version = config.get("policy_version", 0)
        if type(policy_version) is not int or policy_version not in (0, POLICY_VERSION):
            parser.error("Unsupported policy_version")
        strict = policy_version == POLICY_VERSION
        profile = config.get("profile", "library")
        if profile not in ("library", "application"):
            parser.error("Invalid Python profile")
        application = profile == "application"
        quality = config.get("quality", {})
        if not isinstance(quality, dict) or quality.keys() - {
            "formatting",
            "module_root",
            "module_roots",
            "max_module_lines",
            "module_review",
            "max_complexity",
            "module_exceptions",
            "stages",
            "architecture_checks",
        }:
            parser.error("Invalid quality configuration")
        formatting = quality.get("formatting", "required")
        if formatting not in ("required", "advisory", "disabled"):
            parser.error("Invalid quality.formatting")
        if args.profile == "release" and not strict:
            parser.error("Release validation requires mandatory policy")
        stages = quality.get(
            "stages",
            [stage for stage in MANDATORY_STAGES if not (application and stage == "build")]
            if strict
            else ["check", "types", "test", "docs", "size"],
        )
        if (
            not isinstance(stages, list)
            or not stages
            or any(
                not isinstance(stage, str)
                or stage not in {"check", "types", "test", "docs", "size", "build"}
                for stage in stages
            )
            or len(set(stages)) != len(stages)
        ):
            parser.error("Invalid quality stages")
        if strict and missing_stages(stages, application=application):
            parser.error("Policy requires all mandatory validation stages")
        architecture: list[list[str]] = []
        checks = quality.get("architecture_checks", [])
        if not isinstance(checks, list):
            parser.error("architecture_checks must be a list")
        for check in checks:
            if (
                not isinstance(check, list)
                or not check
                or any(not isinstance(arg, str) or not arg for arg in check)
            ):
                parser.error("Architecture checks require a script and optional arguments")
            script = (root / check[0]).resolve()
            if (
                Path(check[0]).is_absolute()
                or not script.is_relative_to(root / "ci")
                or script.suffix != ".py"
                or not script.is_file()
            ):
                parser.error("Architecture scripts must be Python files inside ci/")
            architecture.append([sys.executable, str(script), *check[1:]])
        size: list[list[str]] = []
        module_root = quality.get("module_root")
        module_roots = quality.get("module_roots")
        if module_roots is not None:
            if module_root is not None:
                parser.error("Configure module_root or module_roots, not both")
            if not isinstance(module_roots, list) or not module_roots:
                parser.error("module_roots must be a nonempty list")
        else:
            module_roots = [] if module_root is None else [module_root]
        limit = quality.get("max_module_lines", DEFAULT_MODULE_LIMIT)
        if type(limit) is not int or limit < 1:
            parser.error("max_module_lines must be a positive integer")
        if strict and limit != DEFAULT_MODULE_LIMIT:
            parser.error("Policy requires the standard module limit")
        review = quality.get("module_review", False)
        complexity = quality.get("max_complexity")
        if type(review) is not bool or (review and strict):
            parser.error("Advisory module review requires non-strict policy")
        if complexity is not None and (type(complexity) is not int or complexity < 1):
            parser.error("max_complexity must be a positive integer")
        if (review or complexity is not None) and not module_roots:
            parser.error("Maintainability settings require source roots")
        source_roots: list[Path] = []
        for module_root in module_roots:
            if not isinstance(module_root, str) or not module_root:
                parser.error("module_root must be a relative directory")
            source_root = (root / module_root).resolve()
            if (
                Path(module_root).is_absolute()
                or not source_root.is_relative_to(root)
                or not source_root.is_dir()
            ):
                parser.error("module_root must be inside the repository")
            if any(
                source_root.is_relative_to(previous) or previous.is_relative_to(source_root)
                for previous in source_roots
            ):
                parser.error("Module roots must not overlap")
            source_roots.append(source_root)
        if source_roots:
            command = validator("forge_ci.module_size", "--max-lines", str(limit))
            for source_root in source_roots:
                command.extend(["--root", str(source_root)])
            if "module_roots" in quality:
                command.extend(["--repository-root", str(root)])
            if review:
                command.append("--advisory")
            size = [command]
            if complexity is not None:
                size.append(
                    [
                        "ruff",
                        "check",
                        "--isolated",
                        "--select",
                        "C901",
                        "--config",
                        f"lint.mccabe.max-complexity={complexity}",
                        *[str(path) for path in source_roots],
                    ]
                )
        exception_file = quality.get("module_exceptions")
        if exception_file is not None:
            if not isinstance(exception_file, str) or not size:
                parser.error("Module exceptions require a configured source root")
            exception_path = (root / exception_file).resolve()
            if (
                Path(exception_file).is_absolute()
                or not exception_path.is_relative_to(root)
                or not exception_path.is_file()
            ):
                parser.error("Module exceptions must be a file inside the repository")
            size[0].extend(["--exceptions", str(exception_path)])
        diagnostics = config.get("diagnostics", {})
        if not isinstance(diagnostics, dict) or diagnostics.keys() - {
            "persist_logs",
            "clipboard_on_failure",
            "retention_days",
        }:
            parser.error("Invalid diagnostics configuration")
        for key in ("persist_logs", "clipboard_on_failure"):
            if type(diagnostics.get(key, True)) is not bool:
                parser.error(f"{key} must be a boolean")
        retention = diagnostics.get("retention_days", DEFAULT_LOG_RETENTION)
        if type(retention) is not int or retention < 0:
            parser.error("retention_days must be a nonnegative integer")
        testing = config.get("testing", {})
        if not isinstance(testing, dict) or testing.keys() - {
            "parallel",
            "incremental",
            "always_run",
            "exclusive",
            "distribution",
            "max_workers",
            "worker_mib",
            "local_timeout",
            "faulthandler_timeout",
            "timeout",
            "verbose",
            "discovery",
            "gui",
        }:
            parser.error("Invalid testing configuration")
        always_run = testing.get("always_run", [])
        if not isinstance(always_run, list) or not all(
            isinstance(p, str) and p for p in always_run
        ):
            parser.error("testing.always_run requires a list of pytest node patterns")
        if not isinstance(testing.get("incremental", True), bool):
            parser.error("testing.incremental requires a boolean")
        gui = GuiConfig.parse(testing["gui"]) if "gui" in testing else None
        discovery = testing.get("discovery", "default")
        if discovery not in ("default", "colocated"):
            parser.error("Invalid test discovery mode")
        if strict:
            testing.setdefault("faulthandler_timeout", DEFAULT_FAULTHANDLER_TIMEOUT)
            testing.setdefault("timeout", DEFAULT_TEST_TIMEOUT)
            testing.setdefault("verbose", True)
            diagnostics.setdefault("persist_logs", True)
            if (
                testing["timeout"] != DEFAULT_TEST_TIMEOUT
                or testing["faulthandler_timeout"] != DEFAULT_FAULTHANDLER_TIMEOUT
                or testing["verbose"] is not True
                or diagnostics["persist_logs"] is not True
                or diagnostics.get("clipboard_on_failure", True) is not True
                or retention != DEFAULT_LOG_RETENTION
            ):
                parser.error("Policy requires standard testing and diagnostics")
        for key in ("faulthandler_timeout", "timeout", "local_timeout"):
            value = testing.get(key, 0)
            if type(value) is not int or value < 0:
                parser.error(f"{key} must be a nonnegative integer")
        if type(testing.get("verbose", False)) is not bool:
            parser.error("verbose must be a boolean")
        provisioning = config.get("environment", {})
        if not isinstance(provisioning, dict) or provisioning.keys() - {
            "termux_no_deps",
            "constraints",
        }:
            parser.error("Invalid environment configuration")
        if type(provisioning.get("termux_no_deps", False)) is not bool:
            parser.error("termux_no_deps must be a boolean")
        constraints = provisioning.get("constraints")
        constraint_path: Path | None = None
        if constraints is not None:
            if not isinstance(constraints, str) or not constraints:
                parser.error("constraints must be a relative file path")
            constraint_path = (root / constraints).resolve()
            if (
                Path(constraints).is_absolute()
                or not constraint_path.is_relative_to(root)
                or not constraint_path.is_file()
            ):
                parser.error("constraints must be a file inside the repository")
        documentation = config.get("documentation", {})
        if not isinstance(documentation, dict):
            parser.error("Invalid documentation configuration")
        docs_root = config.get("doxygen_root")
        doxygen_enabled = documentation.get("doxygen_docstrings")
        if doxygen_enabled is not None and type(doxygen_enabled) is not bool:
            parser.error("doxygen_docstrings must be a boolean")
        if doxygen_enabled is False and docs_root is not None:
            parser.error("doxygen_docstrings conflicts with doxygen_root")
        if doxygen_enabled is True and docs_root is None:
            docs_root = quality.get("module_root")
        if doxygen_enabled is True and docs_root is None:
            parser.error("doxygen_docstrings requires quality.module_root")
        docs: list[list[str]] = []
        if docs_root is not None:
            if not isinstance(docs_root, str) or not docs_root:
                parser.error("doxygen_root must be a nonempty relative path")
            source = (root / docs_root).resolve()
            if (
                Path(docs_root).is_absolute()
                or not source.is_relative_to(root)
                or not source.is_dir()
            ):
                parser.error("doxygen_root must be a directory inside the repository")
            docs = [validator("forge_ci_engine.check_docstrings", "--root", str(source))]
        documentation = config.get("documentation", {})
        if not isinstance(documentation, dict) or documentation.keys() - {
            "markdown_links",
            "mermaid_legends",
            "mermaid_legend_class",
            "doxygen_generate",
            "doxygen_version",
            "doxygen_config",
            "interface_contracts",
            "doxygen_docstrings",
        }:
            parser.error("Invalid documentation configuration")
        for key in ("markdown_links", "mermaid_legends", "doxygen_generate"):
            if type(documentation.get(key, False)) is not bool:
                parser.error(f"{key} must be a boolean")
        if type(documentation.get("interface_contracts", False)) is not bool:
            parser.error("interface_contracts must be a boolean")
        if documentation.get("interface_contracts"):
            docs.append(validator("forge_ci.interface_docs", "--root", str(root)))
        if documentation.get("markdown_links"):
            docs.append(markdown(root))
        if documentation.get("mermaid_legends"):
            legend = documentation.get("mermaid_legend_class")
            if not isinstance(legend, str) or not legend.strip():
                parser.error("mermaid_legend_class is required")
            docs.append(mermaid(root, legend))
        if args.action == "docs-build":
            if not documentation.get("doxygen_generate"):
                parser.error("Doxygen generation is not enabled")
            version = documentation.get("doxygen_version")
            filename = documentation.get("doxygen_config", "Doxyfile")
            if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
                parser.error("Configure an exact Doxygen version")
            if strict and version != TOOL_VERSIONS["doxygen"]:
                parser.error("Policy requires the pinned Doxygen version")
            if not isinstance(filename, str):
                parser.error("Invalid Doxygen configuration path")
            doxyfile = (root / filename).resolve()
            if (
                Path(filename).is_absolute()
                or not doxyfile.is_relative_to(root)
                or not doxyfile.is_file()
            ):
                parser.error("Doxygen configuration must be inside the repository")
            docs.append(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "forge_ci.doxygen",
                    version,
                    str(doxyfile),
                ]
            )
        if strict and args.action in {"validate", "fix"}:
            if not (docs_root or documentation.get("interface_contracts")) or not size:
                parser.error("Policy requires Doxygen validation and quality.module_root")
            if not documentation.get("markdown_links") or not documentation.get("mermaid_legends"):
                parser.error("Policy requires Markdown and Mermaid validation")
            if documentation.get("mermaid_legend_class") != "forge-diagram-legend":
                parser.error("Policy requires the forge-diagram-legend class")
        if args.action in {"validate", "fix"} and "stages" in quality:
            if "docs" in stages and not docs:
                parser.error("Explicit docs stage requires a documentation validator")
            if "size" in stages and not size:
                parser.error("Explicit size stage requires quality.module_root")
        if args.action == "docs" and not docs:
            parser.error("Configure at least one documentation validator")
        if not (root / "pyproject.toml").is_file():
            parser.error("Repository must contain pyproject.toml")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    android = is_termux()
    if args.extra and args.action != "setup":
        parser.error("--extra is only supported by setup")
    if args.action == "create-env":
        try:
            interpreter = provision(root)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            parser.error(str(exc))
        print(f"Quality interpreter: {interpreter}")
        return 0
    skip_package = args.profile == "quick" and not args.with_build and "build" in stages
    if args.with_build and "build" not in stages:
        parser.error("No configured Python build stage")
    verify_command = [sys.executable, "-I", "-m", "forge_ci.verify_tools"]
    if args.action == "build" or (
        args.action in {"validate", "fix", "setup", "setup-tools", "doctor"}
        and not skip_package
        and (not application or "build" in stages)
    ):
        verify_command.append("--require-build")
    from forge_ci_engine.incremental import MANIFEST, VERSION, PytestRun, available

    revision_command = [sys.executable, "-I", "-m", "forge_ci.revisions"]
    if args.action == "doctor":
        plan = [verify_command, [sys.executable, "-I", "-m", "forge_ci.dependencies"]]
        plan.append([sys.executable, "-I", "-m", "forge_ci.environment_health"])
    elif args.action == "setup-tools":
        if sys.prefix == sys.base_prefix:
            parser.error("Activate a dedicated quality virtual environment first")
        pins = [
            f"{tool}=={TOOL_VERSIONS[tool]}"
            for tool in ("ruff", "mypy", "pytest")
            if not (android and tool == "ruff")
        ]
        pins.append("rich>=13")
        if testing.get("incremental"):
            pins.append(f"pytest-testmon=={VERSION}")
        if not application or "build" in stages:
            pins.append("build>=1.2")
        plan = [
            [sys.executable, "-m", "pip", "install", *pins],
            verify_command,
        ]
        if not android:
            plan.insert(
                0,
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--upgrade",
                    "pip",
                    "setuptools>=77",
                    "wheel",
                ],
            )
        plan.append([*revision_command, "sync", "--environment", "quality"])
        plan.append([sys.executable, "-I", "-m", "forge_ci.dependencies"])
    elif args.action == "setup":
        if application:
            parser.error("Application dependencies require the existing project setup")
        if sys.prefix == sys.base_prefix:
            parser.error("Activate a dedicated quality virtual environment first")
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", extra) for extra in args.extra):
            parser.error("Invalid dependency extra")
        extras = ",".join(args.extra)
        target = f".[{extras}]" if extras else "."
        install = [sys.executable, "-m", "pip", "install"]
        if android and provisioning.get("termux_no_deps"):
            install.append("--no-deps")
        if constraint_path is not None:
            install.extend(["-c", str(constraint_path)])
        selected_extras = [value for extra in args.extra for value in ("--extra", extra)]
        plan = [
            [*revision_command, "protect", *selected_extras],
            [*install, "-e", target],
            [*revision_command, "sync", *selected_extras],
            [*revision_command, "check", *selected_extras],
            [sys.executable, "-I", "-m", "forge_ci.dependencies"],
        ]
        if strict:
            pins = [
                f"{tool}=={TOOL_VERSIONS[tool]}"
                for tool in ("ruff", "mypy", "pytest")
                if not (android and tool == "ruff")
            ]
            pins.append("rich>=13")
            if testing.get("incremental"):
                pins.append(f"pytest-testmon=={VERSION}")
            pins.append("build>=1.2")
            plan.insert(0, [sys.executable, "-m", "pip", "install", *pins])
            plan.append(verify_command)
    elif args.action == "types-report":
        plan = [[sys.executable, "-I", "-m", "forge_ci.typing_report", "--root", str(root)]]
    elif args.action == "architecture":
        if not architecture:
            parser.error("Configure quality.architecture_checks first")
        plan = architecture
    elif args.action == "size":
        if not size:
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
            plan.append(validator("forge_ci.whitespace"))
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
                continue
            lint_plan.append(command)
            if (
                command[:2] == ["ruff", "check"]
                and "--fix" not in command
                and "--select" not in command
            ):
                lint_plan.append(
                    [
                        "ruff",
                        "check",
                        "--isolated",
                        "--no-fix",
                        "--select",
                        MANDATORY_RUFF_RULES,
                        ".",
                    ]
                )
        plan = lint_plan
    observation: tuple[list[str], int] | None = None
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
                        or args.live_tests
                        or any(
                            flag not in ("-q", "-v", "-rs") and not flag.startswith("--junitxml=")
                            for flag in forwarded
                        )
                    ),
                    not (hosted or forwarded or gui or args.live_tests),
                    args.suite or "all",
                    discovery,
                )
            except ValueError as exc:
                parser.error(str(exc))
            if complete or testing.get("parallel"):
                command[3:3] = ["-p", "forge_ci_engine.telemetry"]
                if complete:
                    command.insert(3, "--forge-release-validation")
            command[3:3] = options
            if args.explain_plan or options:
                print("Pytest:", reason, flush=True)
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
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    environment["FORGE_CLIPBOARD_DISABLED"] = "1"
    if android:
        for variable in (
            "OPENBLAS_NUM_THREADS",
            "OMP_NUM_THREADS",
            "MKL_NUM_THREADS",
            "NUMEXPR_NUM_THREADS",
        ):
            environment.setdefault(variable, "1")
    if strict and args.action in {"validate", "fix"} and not correction_only:
        plan.insert(0, verify_command)
        dependency = [sys.executable, "-I", "-m", "forge_ci.dependencies"]
        plan.remove(dependency)
        plan[1:1] = [
            dependency,
            [sys.executable, "-I", "-m", "forge_ci.environment_health"],
        ]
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
        plan[:0] = [
            verify_command,
            [sys.executable, "-I", "-m", "forge_ci.dependencies"],
            [sys.executable, "-I", "-m", "forge_ci.environment_health"],
        ]
    if not correction_only and args.action in {
        "validate",
        "fix",
        "check",
        "types",
        "test",
        "build",
        "doctor",
    }:
        plan.insert(0, [*revision_command, "check"])
    if args.action == "setup-tools" or (strict and args.action == "setup"):
        plan.append([sys.executable, "-I", "-m", "forge_ci.environment_health", "--record"])
    if args.action in {"validate", "fix"} and not correction_only:
        plan.extend(checks)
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
    results: list[tuple[str, str, float, int | None]] = []
    if skip_package:
        results.append(("Package build", "SKIP", 0.0, None))
    if args.skip_tests:
        results.append(("pytest", "SKIP", 0.0, None))
    blocked = False
    labeled: list[tuple[str, int, int]] = []
    diagnostic_ranges: list[tuple[int, int]] = []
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
                    diagnostic_ranges.append((stage_start, log.tell()))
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
                if cache_key is not None:
                    completed_at = cache.lookup(cache_stage, cache_key)
                    if args.explain_plan and completed_at is None:
                        print(
                            f"{cache_stage}: no valid evidence for {cache_key[:12]} ({cache.explain(cache_stage)})"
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
            )
            pytest_run = None
            stage_environment = environment
            if cache_stage == "pytest":
                executable_command = executable_command.copy()
                stage_environment = environment.copy()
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
                    "forge_ci.pytest_events",
                    "-p",
                    "forge_ci_engine.testmon_adapter",
                ]
            if live_tests:
                executable_command = [
                    *executable_command[:3],
                    "-p",
                    "forge_ci.pytest_live",
                    "-vv",
                    "--color=no",
                    *executable_command[3:],
                ]
            heading = "+ " + " ".join(executable_command)
            renderer.output((heading + "\n").encode())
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
                        renderer.cancel()
                        message = "Cancelling validation..."
                        renderer.output((message + "\n").encode())
                        log.write((message + "\n").encode())
                        log.flush()
                        timer.cancel()
                        cancel_process(process)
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
                        stage_outcome(command, result)
                        if args.action in {"validate", "fix"}
                        else ("FAIL" if result else "PASS")
                    )
                    if (
                        result == 1
                        and formatting == "advisory"
                        and command[:2] == ["ruff", "format"]
                        and "--check" in command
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
                summary = pytest_run.finish(
                    results[-1][1] == "PASS" and results[-1][3] == 0, results[-1][2]
                )
                renderer.output((summary + "\n").encode())
                log.write((summary + "\n").encode())
                log.flush()
            renderer.stage(StageEvent(name, results[-1][1], results[-1][2]))
            if (
                results[-1][1] in {"WARN", "FAIL", "CANCELLED"}
                or "forge_ci.advanced_cli" in command
            ):
                labeled.append((name, stage_start, log.tell()))
                diagnostic_ranges.append((stage_start, log.tell()))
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
                diagnostic_ranges.append((stage_start, log.tell()))
        record(root, "python", results, status, log, labeled, repr(arguments))
        summary_text = validation_summary(results, status)
        detailed = bool(status or any(row[1] == "WARN" for row in results) or args.advanced)
        if not (was_live and detailed):
            print(summary_text, flush=True)
        log.write((summary_text + "\n").encode())
        log.flush()
        if detailed:
            summary = quality_report(root, log, diagnostic_ranges, summary_text, log_path)
            if was_live:
                print(summary.decode("utf-8", errors="replace"), flush=True)
            try:
                store = DiagnosticStore(root)
                store.append(summary)
            except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
                print(f"Diagnostic storage unavailable: {exc}", file=sys.stderr)
            if clipboard:
                submit(summary, copy)
        elif args.action in {"validate", "fix"}:
            summary = quality_report(root, log, [], summary_text, log_path)
            try:
                DiagnosticStore(root).append(summary)
            except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
                print(f"Diagnostic storage unavailable: {exc}", file=sys.stderr)
            if clipboard:
                submit(summary, copy)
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
    """Publish one correction snapshot only after all language gates pass."""
    publication = Publication(root, include_existing=include_existing)
    native_config = {
        "schema_version": config.get("schema_version"),
        "language": "cpp" if config["language"] == "mixed" else config["language"],
        "native": config.get("native"),
    }
    if config["language"] != "mixed":
        native_config = config
    original_argv = sys.argv
    try:
        sys.argv = ["forge-ci", "--repo", str(root), "format"]
        status = main(_config=native_config)
        if status:
            return status
        if config["language"] == "mixed":
            python_config = {key: value for key, value in config.items() if key != "native"}
            python_config["language"] = "python"
            sys.argv = ["forge-ci", "--repo", str(root), "fix"]
            status = main(_config=python_config, _publication=publication)
            if status:
                return status
        else:
            publication.capture()
        sys.argv = ["forge-ci", "--repo", str(root), "--profile", "full", "validate"]
        status = main(_config=native_config)
        if status:
            return status
        return publication.finish()
    finally:
        sys.argv = original_argv
