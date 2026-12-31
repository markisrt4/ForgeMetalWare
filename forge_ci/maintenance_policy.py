"""Authorization and eligibility policy for transactional maintenance."""

import argparse
import os
import tomllib
from pathlib import Path
from typing import Any

from forge_ci.maintenance_assets import POLICY
from forge_ci.maintenance_inventory import kind
from forge_ci.maintenance_paths import inventory, regular
from forge_ci.publish import git, status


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
        tracked = POLICY in inventory(root)
        dirty = not local and bool(status(root))
        if not tracked or dirty:
            reasons = [
                "Maintenance prerequisites failed",
                f"Tracked {POLICY}: {'PASS' if tracked else 'FAIL'}",
            ]
            if not local:
                reasons.append(f"Working tree clean: {'FAIL' if dirty else 'PASS'}")
            if not tracked:
                reasons.append(f"Review and track {POLICY} before retrying maintenance.")
            if dirty:
                changes = git(root, "status", "--porcelain=v1", "--untracked-files=all")
                reasons.extend(
                    [
                        "Maintenance requires a clean checkout.",
                        changes.decode(errors="backslashreplace").rstrip(),
                        "Review git diff, git diff --cached and untracked files.",
                        "A previous quality run may have retained corrections.",
                        "Use forge-clipboard --last to review available diagnostics.",
                        "Commit approved changes or resolve them before retrying.",
                        "No changes have been discarded.",
                    ]
                )
            raise ValueError("\n".join(reasons))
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
