"""Interactive product enrollment and deterministic profile overrides."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from forge_core.ecosystem import Record, location, profile, profiles
from forge_core.redaction import sanitize
from forge_release.discovery import (
    AmbiguousProfile,
    choose_match,
    enrolled,
    enrolled_profiles,
    origin,
    resolve,
    select_profile,
)
from forge_release.evidence import latest
from forge_release.operations import ApprovalRequired, approval
from forge_release.profile_recovery import recover_profile, release_bindings
from forge_release.registry import valid_repository


def interactive(args: argparse.Namespace) -> bool:
    """Never consume stdin in JSON, redirected or preauthorized operation."""
    return not args.json and args.approve is None and sys.stdin.isatty() and sys.stdout.isatty()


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
        "revision": context.revision,
    }
    args.profile = key
    args.distribution = distribution
    approval(args, plan)
    context.recheck(root)
    content = (
        f'name = "{key}"\nprovider = "github"\nowner = "{owner}"\ndistribution = "{distribution}"\n'
        f'[repositories."{product}"]\nbranch = "{target}"\nqualification = {json.dumps(gates)}\n'
    )
    if directory.resolve() != directory:
        raise ValueError("Unsafe profile directory")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
        stream.write(content)
    configured = resolve(root, key, context.repository)
    configured.require_enrollment()
    if (
        configured.policy.get("distribution") != distribution
        or configured.revision != context.revision
        or configured.contract_digest != context.contract_digest
    ):
        raise ValueError("Enrollment changed during configuration")
    return dict(plan, state="configured")


def distribution_hint(repository: str) -> str:
    """Suggest only an unambiguous same-owner destination from local profiles."""
    owner = repository.partition("/")[0]
    candidates = set()
    for key in profiles():
        policy = profile(key)
        distribution = policy.get("distribution", "")
        if (
            policy.get("provider") == "github"
            and policy.get("owner") == owner
            and valid_repository(distribution)
            and distribution.casefold() != repository.casefold()
        ):
            candidates.add(distribution)
    return candidates.pop() if len(candidates) == 1 else ""


def session_profile(
    root: Path,
    repository: str,
    override: str | None = None,
    *,
    prompt: bool = False,
    version: str | None = None,
    fresh: bool = False,
) -> str:
    """Discover a release before using ordinary enrollment as a fallback."""
    override = override or os.getenv("FORGE_PROFILE")
    try:
        names = [select_profile(repository, override)[0]]
    except AmbiguousProfile as conflict:
        names = conflict.names
    compatible: dict[str, Record] = {}
    for key in names:
        try:
            context = resolve(root, key, repository)
            version = version or context.version
            context.require_enrollment()
        except ValueError:
            continue
        compatible[key] = context.policy
    if version:
        bindings = release_bindings(repository, version)
        if bindings:
            return recover_profile(
                repository, bindings, override, interactive=prompt, root=root, fresh=fresh
            )
    if len(names) == 1:
        return names[0]
    return choose_match(repository, compatible, interactive=prompt)[0]


def certification_profile(args: argparse.Namespace, root: Path, *, local: bool) -> None:
    """Select the original product or distribution before recovery can contact GitHub."""
    override = args.profile or os.getenv("FORGE_PROFILE")
    if local:
        repo = origin(root)
        if args.repository and args.repository != repo:
            raise ValueError("Requested repository differs from Git origin")
        args.profile = session_profile(
            root, repo, override, prompt=interactive(args), version=args.version
        )
        return
    repo = args.repository
    if not repo:
        try:
            repo = origin(root)
        except ValueError:
            if not override:
                raise
            repo = profile(override).get("distribution", "")
    bindings = release_bindings(repo, args.version) if args.version else []
    if bindings:
        publication = latest("publication", repo, authenticated_only=True)
        if publication and publication.get("version") == args.version:
            if publication.get("run_id") and args.run != [publication["run_id"]]:
                raise ValueError("Original publication run differs from requested recovery")
            bindings = [b for b in bindings if b["revision"] == publication.get("revision")]
        args.profile = recover_profile(repo, bindings, override, interactive=interactive(args))
        args._recovered_profile = True
    else:
        candidates = {override: profile(override)} if override else enrolled_profiles(repo)
        distributions = {
            key: policy
            for key, policy in candidates.items()
            if enrolled(policy, repo) and policy.get("distribution") == repo
        }
        if not distributions:
            raise ValueError("Recovery requires the configured distribution repository")
        args.profile, _ = choose_match(repo, distributions, interactive=interactive(args))
    args.repository = repo


def dashboard_profile(args: argparse.Namespace, root: Path) -> bool:
    """Resolve local trust before dashboard reads, isolating enrollment approval."""
    if not interactive(args):
        return True
    try:
        repo = origin(root)
    except ValueError:
        if args.action == "advanced-dashboard" and args.repository:
            choose(args, root)
            return True
        raise
    if args.repository and args.repository != repo:
        if args.action == "advanced-dashboard":
            choose(args, root)
            return True
        raise ValueError("Requested repository differs from Git origin")
    selected = session_profile(
        root, repo, args.profile, prompt=True, version=args.version, fresh=args.action == "release"
    )
    context = None
    try:
        context = resolve(root, selected, repo)
        context.require_enrollment()
    except ValueError as exc:
        print(sanitize(f"{repo} ({selected}): {exc}"), file=sys.stderr)
        choices = {}
        for key in sorted(profiles()):
            policy = profile(key)
            if key == selected or not enrolled(policy, repo):
                continue
            try:
                alternative = resolve(root, key, repo)
                alternative.require_enrollment()
            except ValueError:
                continue
            choices[key] = alternative
            print(sanitize(f"{key} / {policy['distribution']}"), file=sys.stderr)
        if choices:
            for key, candidate in choices.items():
                review = sanitize(f"Use {key} / {candidate.policy['distribution']} for {repo}? ")
                answer = input(review + "[y/N] ").strip()
                if answer == key or answer.lower() == "y":
                    selected = key
                    break
            else:
                return False
            if resolve(root, selected, repo) != choices[selected]:
                raise ValueError("Selected profile or checkout changed during review")
        else:
            if context is None:
                if selected in profiles():
                    raise
                context = resolve(root, "standalone", repo)
            if enrolled(context.policy, repo):
                context.require_product_policy()
            context.verify_files(root)
            proposed = re.sub("[^a-zA-Z0-9_-]", "-", repo.split("/")[1])
            key = proposed
            occupied = set(profiles())
            index = 1
            while key in occupied:
                index += 1
                key = f"{proposed}-{index}"
            key = input(f"New local profile name [{key}]: ").strip() or key
            distribution = args.distribution or distribution_hint(repo)
            if distribution:
                distribution = input(f"Distribution [{distribution}]: ").strip() or distribution
            else:
                distribution = input("Trusted DevCore distribution (owner/repository): ").strip()
            if not distribution:
                return False
            request = argparse.Namespace(
                **dict(
                    vars(args),
                    action="configure-profile",
                    repository=repo,
                    profile=key,
                    distribution=distribution,
                    approve=None,
                )
            )
            try:
                configure(request, root)
            except ApprovalRequired as challenge:
                print(sanitize(challenge.plan))
                if input("Create this local enrollment? [y/N] ").strip().lower() != "y":
                    return False
                request.approve = challenge.token
                configure(request, root)
            selected = key
    active = resolve(root, selected, repo)
    active.require_enrollment()
    args.profile, args.repository = selected, repo
    return True
