"""Define Forge CI quality options shared by all adapters."""

import argparse
from pathlib import Path


def quality_parser() -> argparse.ArgumentParser:
    """Construct the local validation argument parser."""
    parser = argparse.ArgumentParser(description="ForgeMetalWare repository quality gates")
    parser.add_argument(
        "--profile",
        choices=["quick", "smart", "full", "release"],
        default="smart",
        help="Quick and Smart select affected Python tests when testmon is available. Full and Release run fresh.",
    )
    parser.add_argument("--check-ssh", action="store_true")
    parser.add_argument("--remote", default="origin")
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
    parser.add_argument("--extra", action="append", default=[])
    parser.add_argument("--advanced", action="store_true")
    parser.add_argument("--quiet", action="store_true", help="Suppress validation stdout")
    parser.add_argument("--display", choices=("standard", "advanced"))
    parser.add_argument("--plain", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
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
    parser.add_argument("--push", action="store_true", help="Publish validated changes")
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
