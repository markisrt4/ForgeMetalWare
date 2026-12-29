"""Interactive product enrollment and deterministic profile overrides."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from forge_core.ecosystem import Record, location, profiles
from forge_release.discovery import origin, resolve, select_profile
from forge_release.operations import approval
from forge_release.registry import valid_repository


def interactive(args: argparse.Namespace) -> bool:
    """Never consume stdin in JSON, redirected or preauthorized operation."""
    return not args.json and not args.approve and sys.stdin.isatty() and sys.stdout.isatty()


def choose(args: argparse.Namespace, root: Path) -> None:
    """Resolve ambiguity before terminal ownership passes to the dashboard."""
    if args.profile or os.getenv("FORGE_PROFILE") or not interactive(args):
        return
    repository = args.repository or origin(root)
    selected, _ = select_profile(repository, interactive=True)
    if selected != "standalone":
        args.profile = selected
    elif (root / "forge-release.toml").exists():
        print(
            "Unenrolled product. Use forge-release configure-profile to create a local profile.",
            file=sys.stderr,
        )


def configure(args: argparse.Namespace, root: Path) -> Record:
    """Create only new user profiles after reviewing the exact enrollment."""
    context = resolve(root, "standalone", args.repository)
    args.repository = context.repository
    key = args.profile or os.getenv("FORGE_PROFILE", "")
    distribution = args.distribution
    if interactive(args):
        key = key or input("New profile name: ").strip()
        distribution = distribution or input("DevCore distribution (owner/repository): ").strip()
    if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]*", key) or key in profiles():
        raise ValueError("Select a new, unused --profile NAME")
    if (
        not valid_repository(distribution)
        or distribution.casefold() == context.repository.casefold()
    ):
        raise ValueError("Specify a distinct --distribution OWNER/REPOSITORY")
    owner, product = context.repository.split("/")
    target = context.contract["target"]
    gates = context.contract["qualification"]
    directory = location("config") / "profiles"
    path = directory / (key + ".toml")
    plan = {
        "repository": context.repository,
        "distribution": distribution,
        "profile": key,
        "target": target,
        "qualification": gates,
        "path": str(path),
        "contract": context.contract_digest,
    }
    args.profile = key
    args.distribution = distribution
    approval(args, plan)
    context.recheck(root)
    content = (
        f'name = "{key}"\nprovider = "github"\nowner = "{owner}"\ndistribution = "{distribution}"\n'
        f'[repositories."{product}"]\nbranch = "{target}"\nqualification = {json.dumps(gates)}\n'
    )
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(content)
    return dict(plan, state="configured")
