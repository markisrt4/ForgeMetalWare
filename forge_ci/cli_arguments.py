"""Define Forge CI quality options shared by all adapters."""

import argparse
import os
from pathlib import Path


def quality_parser() -> argparse.ArgumentParser:
    """Construct the local validation argument parser."""
    parser = argparse.ArgumentParser(description="ForgeMetalWare repository quality gates")
    parser.add_argument("--profile", choices=["quick", "smart", "full", "release"])
    parser.add_argument("--check-ssh", action="store_true")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--list-tests", action="store_true", help="List native CTest tests")
    for selector in ("name", "suite", "label", "executable"):
        parser.add_argument(f"--test-{selector}", help=f"Exact native CTest {selector}")
    parser.add_argument("--changed-tests", action="store_true")
    parser.add_argument(
        "--with-build",
        action="store_true",
        help="Include the configured Python package build in Quick validation",
    )
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--cache",
        choices=["inspect", "clear", "preview"],
        help="Inspect or clear local stage evidence with validate, or preview selection with test.",
    )
    workers = parser.add_mutually_exclusive_group()
    workers.add_argument("--workers")
    workers.add_argument("--serial", dest="workers", action="store_const", const="1")
    parser.add_argument("--explain-plan", action="store_true")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument(
        "--fail-fast", action="store_true", help="Stop after the first failed stage"
    )
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--extra", action="append", default=[])
    selection.add_argument("--no-extras", action="store_true")
    parser.add_argument("--advanced", action="store_true")
    parser.add_argument("--quiet", action="store_true", help="Suppress validation stdout")
    parser.add_argument("--display", choices=("standard", "advanced"))
    parser.add_argument("--plain", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview init or local validate/fix corrections without applying changes",
    )
    parser.add_argument("--no-fix", action="store_true", help="Run validate or fix read-only")
    parser.add_argument(
        "--autonomous",
        "--transactional",
        action="store_true",
        help="Request managed correction and qualification with rollback on failure",
    )
    parser.add_argument(
        "--evidence-repository",
        help="Reuse or record local release validation for owner/name. Use --force to refresh",
    )
    parser.add_argument(
        "--update", action="store_true", help="Add missing consumer policy settings"
    )
    parser.add_argument("--language", choices=("python", "c", "cpp", "mixed"))
    parser.add_argument("--project-profile", choices=("library", "application"))
    parser.add_argument("--module-root", action="append")
    parser.add_argument("--native-root", action="append")
    parser.add_argument("--cmake-directory")
    parser.add_argument("--rule", action="append", default=[])
    parser.add_argument("--static-only", action="store_true")
    parser.add_argument(
        "--live-tests",
        action="store_true",
        help="Show the current pytest test in place",
    )
    parser.add_argument(
        "--no-cache-results",
        action="store_true",
        help="Run Python stages without cached results",
    )
    parser.add_argument("--check", action="store_true", help="Read-only quality validation")
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Fast-forward a clean branch before validation",
    )
    parser.add_argument("--suite", choices=("unit", "integration", "all"))
    publication = parser.add_mutually_exclusive_group()
    publication.add_argument("--push", action="store_true", help="Publish validated changes")
    publication.add_argument(
        "--no-push", action="store_true", help="Disable policy-authorized automatic publication"
    )
    parser.add_argument(
        "--include-existing",
        action="store_true",
        help="Include existing unstaged tracked changes in validated publication",
    )
    parser.add_argument(
        "action",
        choices=(
            "check",
            "format",
            "fix",
            "types",
            "types-report",
            "types-fix",
            "test",
            "build",
            "validate",
            "static",
            "quality",
            "docs",
            "docs-build",
            "setup",
            "init",
            "policy-preflight",
            "size",
            "architecture",
            "cpp-naming",
            "setup-tools",
            "sync-tools",
            "create-env",
            "doctor",
        ),
    )
    return parser


def configure_display(config: dict[str, object], parser: argparse.ArgumentParser) -> None:
    """Apply the configured display mode without overriding the environment."""
    display = config.pop("display", {})
    if (
        not isinstance(display, dict)
        or display.keys() - {"mode"}
        or display.get("mode", "standard") not in ("standard", "advanced")
    ):
        parser.error("Display configuration requires mode standard or advanced")
    if "mode" in display:
        os.environ.setdefault("FORGE_CI_DISPLAY", display["mode"])


def validation_profile(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    arguments: list[str],
    hosted: bool,
    publishing: bool,
    forwarded: bool = False,
) -> bool:
    """Resolve quality mode and reject incomplete certification requests."""
    args.profile = args.profile or ("full" if args.check else "smart")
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
    if args.no_fix and args.action not in {"validate", "fix"}:
        parser.error("--no-fix requires validate or fix")
    if args.no_fix and (args.push or args.autonomous or args.dry_run or args.advanced):
        parser.error("--no-fix cannot correct or publish")
    if args.action == "fix" and (args.no_fix or hosted or args.profile == "release"):
        if args.push or args.advanced or args.dry_run or args.autonomous:
            parser.error("Read-only qualification cannot correct or publish")
        args.action = "validate"
    if args.profile == "quick" and args.action == "fix" and "quality" not in arguments:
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
    if args.skip_tests:
        if args.action not in {"validate", "fix"} or hosted or args.push or complete or publishing:
            parser.error("Skipping tests requires local development validation")
        args.skip_tests = True
        print("SKIP unit tests: development only, not certification")
    return complete


def native_selection(
    parser: argparse.ArgumentParser, args: argparse.Namespace, restricted: bool
) -> tuple[dict[str, str], bool]:
    """Validate development selections before maintenance or evidence dispatch."""
    filters = {
        key: value
        for key in ("name", "suite", "label", "executable")
        if (value := getattr(args, f"test_{key}")) is not None
    }
    targeted = bool(filters or args.list_tests or args.changed_tests)
    if targeted and (
        args.action not in {"test", "validate"}
        or restricted
        or args.suite
        or args.push
        or args.extra
        or args.profile in {"full", "release"}
        or args.static_only
        or args.skip_tests
        or args.cache
        or args.autonomous
        or args.sync
        or not all(filters.values())
        or (args.list_tests and args.action != "test")
        or (args.changed_tests and (filters or args.list_tests))
    ):
        parser.error("Select tests only in local development without conflicting selections")
    return filters, targeted
