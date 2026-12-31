"""Resolve trusted inputs and coordinate a reviewable onboarding transaction."""

import argparse
import os
import shlex
import subprocess
import sys
from collections.abc import Callable
from contextlib import ExitStack
from copy import copy
from pathlib import Path
from typing import Any

from forge_ci import consumer
from forge_ci.github_tools import repository
from forge_ci.onboarding_adoption import adopt
from forge_ci.onboarding_apply import verify_checkout
from forge_ci.onboarding_enrollment import enrollment, propose, validate_branch
from forge_ci.onboarding_preflight import preflight
from forge_ci.registry import valid_repository
from forge_core.ecosystem import compatible, profile, requirements
from forge_core.platform import resolve, snapshot
from forge_release.discovery import AmbiguousProfile, git, origin, select_profile
from forge_release.evidence import latest
from forge_release.onboarding_release import published_pin

Plan = dict[str, Any]


def release_pin(args: argparse.Namespace) -> dict[str, str]:
    """Validate a complete independent pin before rendering or adopting files."""
    pin = {
        "repository": args.distribution,
        "version": args.version,
        "manifest": args.manifest_sha256,
    }
    consumer._validate_pin(pin)
    return pin


def ecosystem(args: argparse.Namespace, root: Path | None) -> Plan:
    """Resolve one operator-controlled profile before considering any consumer inputs."""
    from forge_release.profile_setup import interactive

    explicit = getattr(args, "ecosystem_profile", None)
    if not root or not (root / ".git").exists():
        args.ecosystem_profile = explicit or os.getenv("FORGE_PROFILE") or "standalone"
        return profile(explicit) if explicit else profile()
    prompt = not os.getenv("CI") and interactive(
        argparse.Namespace(json=args.json, approve=args.apply or args.preflight)
    )
    try:
        key, policy = select_profile(
            origin(root), explicit, interactive=prompt, onboarding=tuple(args.repository)
        )
    except AmbiguousProfile as exc:
        executable = Path(sys.argv[0])
        launcher = [str(executable.absolute()) if executable.name == "forge-ci" else "forge-ci"]
        if executable.name == "__main__.py":
            launcher = [sys.executable, "-m", "forge_ci"]
        preview = [*launcher, "--repo", str(root), "onboard", *args.repository, "--dry-run"]
        if args.json:
            preview.append("--json")
        if args.offline:
            preview.extend(["--offline", str(args.offline)])
        for branch in args.branch or []:
            preview.append("--branch=" + branch)
        commands = [shlex.join([*preview, "--profile=" + name]) for name in exc.names]
        raise ValueError(
            "Ambiguous onboarding profiles. Choose one preview command:\n" + "\n".join(commands)
        ) from exc
    args.ecosystem_profile = key
    return policy


def defaults(args: argparse.Namespace, root: Path | None = None) -> None:
    """Select a trusted profile and installed receipt, never consumer-supplied hashes."""
    policy = ecosystem(args, root)
    args.pin_source = "explicit"
    if args.distribution and args.version and args.manifest_sha256:
        release_pin(args)
        return
    args.distribution = (
        args.distribution
        or os.getenv("FORGE_CI_DIST_REPOSITORY")
        or policy.get("onboarding_distribution")
        or policy.get("distribution")
    )
    if not args.distribution:
        return
    if not valid_repository(args.distribution):
        raise ValueError("Invalid distribution repository")
    state = snapshot(readonly=True)
    limits = requirements(policy.get("platform", {}))
    installed = state["channels"].get(limits["channel"])
    args.installed_runtime_version = installed
    version = args.version or limits.get("exact")
    if not version and not getattr(args, "offline", None) and limits["channel"] == "stable":
        try:
            number, digest = published_pin(args.distribution, None)
        except (OSError, ValueError) as exc:
            args.pin_error = str(exc)
            return
        if not compatible(number, limits):
            raise ValueError("Choose a --version compatible with the selected platform profile")
        if args.manifest_sha256 and args.manifest_sha256 != digest:
            raise ValueError("Manifest conflicts with published release evidence")
        args.version, args.manifest_sha256 = number, digest
        args.pin_source = "GitHub release asset digest"
        release_pin(args)
        return
    version = version or installed
    if version and not compatible(version, limits):
        raise ValueError("Choose a --version compatible with the selected platform profile")
    if version and version in state["versions"]:
        receipt = resolve(state, requirements(policy.get("platform", {}), {"exact": version}))
        args.version = version
        if args.manifest_sha256 and args.manifest_sha256 != receipt["digest"]:
            raise ValueError("Manifest conflicts with trusted runtime receipt")
        args.manifest_sha256 = receipt["digest"]
        args.pin_source = "installed runtime receipt"
        release_pin(args)
        return
    if not version and policy.get("onboarding_distribution") == args.distribution:
        publication = latest("publication", policy["distribution"], authenticated_only=True)
        if publication.get("publish") == "verified" and publication.get("state") == "verified":
            version = publication["version"]
    args.version = version
    if version:
        from forge_release.product_publication import publication_scope

        verified = latest(
            "product-verified",
            publication_scope(args.distribution, version),
            authenticated_only=True,
        )
        if verified:
            checksums = verified["checksums"]
            if checksums["file"] != "SHA256SUMS" or verified["provenance"]["verified"] is not True:
                raise ValueError("Invalid release evidence")
            if args.manifest_sha256 and args.manifest_sha256 != checksums["sha256"]:
                raise ValueError("Conflicting release evidence")
            args.manifest_sha256 = checksums["sha256"]
            args.pin_source = "authenticated release receipt"
    if args.version and args.manifest_sha256:
        release_pin(args)
        return
    if getattr(args, "offline", None):
        return
    try:
        number, digest = published_pin(args.distribution, version)
    except (OSError, ValueError) as exc:
        args.pin_error = str(exc)
        return
    if not compatible(number, limits):
        raise ValueError("Choose a --version compatible with the selected platform profile")
    if args.manifest_sha256 and args.manifest_sha256 != digest:
        raise ValueError("Manifest conflicts with published release evidence")
    args.version, args.manifest_sha256 = number, digest
    args.pin_source = "GitHub release asset digest"
    release_pin(args)


def locate(root: Path, args: argparse.Namespace, plan: Plan) -> Path | None:
    """Discover only direct siblings and verify identity before reading local policy."""
    parent = Path(args.checkout_root) if args.checkout_root else root.parent
    path = Path(args.checkout) if args.checkout else parent / args.repository.split("/")[1]
    if not args.checkout and not path.exists() and not path.is_symlink():
        if args.adopt:
            raise ValueError(f"Missing checkout for {args.repository}")
        return None
    if Path(os.path.abspath(path)) != path.resolve() or path.resolve() == root.resolve():
        raise ValueError("Unsafe consumer checkout")
    try:
        if origin(path).casefold() != args.repository.casefold():
            raise ValueError("Checkout origin mismatch")
        branch = git(path, "branch", "--show-current")
        revision = git(path, "rev-parse", "--verify", "HEAD")
        plan.update(
            checkout=str(path.resolve()),
            adoption_branch=branch or None,
            adoption_revision=revision,
        )
        if not branch:
            raise ValueError("Detached HEAD. Select the intended adoption branch manually")
        validate_branch(branch)
    except (ValueError, subprocess.CalledProcessError) as exc:
        if args.checkout or args.adopt:
            raise
        plan["checkout_warning"] = str(exc)
        return None
    return path


def prepare(args: argparse.Namespace, plan: Plan) -> dict[str, Any] | None:
    """Propose release sync independently from the qualification branch."""
    plan["qualification_branch"] = plan["branch"]
    plan["release_branch"] = (
        None if args.qualification_only else args.release_branch or plan["default_branch"]
    )
    if plan["release_branch"] and plan["release_branch"] != plan["branch"]:
        plan["release_review"] = "Review policy and pins on the separate release branch"
    if (
        not args.module_root
        or not args.docs
        or plan["language"] == "unknown"
        or (plan["language"] == "mixed" and not plan["native_roots"])
    ):
        plan["enrollment_blocker"] = "Specify language and applicable source roots"
        return None
    entry = enrollment(
        args.repository,
        plan["branch"],
        args.module_root,
        args.docs,
        language=plan["language"],
        quality_extras=plan["quality_extras"],
        module_roots=plan["module_roots"],
        native_roots=plan["native_roots"],
        validation_only=True,
        release_branch=plan["release_branch"],
    )
    if "release" in entry:
        entry["release"]["pins"] = plan["layout"]
    plan["enrollment"] = entry
    return entry


def run(
    root: Path, args: argparse.Namespace, planner: Callable[[Path, argparse.Namespace], Plan]
) -> tuple[Plan | list[Plan], int]:
    """Plan all targets first, then apply approved changes in one rollback scope."""
    targets = args.repository
    if args.use_gh_auth and not (args.preflight or args.apply):
        raise ValueError("--use-gh-auth requires --preflight or --apply")
    if len(targets) > 1 and (args.checkout or args.assessment_checkout):
        raise ValueError("Use --checkout-root for multiple repositories")
    if args.checkout and args.checkout_root:
        raise ValueError("Choose --checkout or --checkout-root")
    if not all(valid_repository(target) for target in targets):
        raise ValueError("Expected owner/repository")
    if len({target.split("/")[1].casefold() for target in targets}) != len(targets):
        raise ValueError("Duplicate repository name")
    branches: dict[str, str] = {}
    for option in args.branch or []:
        name, _, branch = option.rpartition("=")
        if name in branches or (name and name not in targets) or option.startswith("="):
            raise ValueError("Unknown or duplicate branch target")
        validate_branch(branch)
        branches[name] = branch
    if args.release_branch is not None:
        validate_branch(args.release_branch)
    if args.apply:
        owner = repository(root).split("/")[0].casefold()
        if any(target.split("/")[0].casefold() != owner for target in targets):
            raise ValueError("Consumer must belong to the registry owner")
    explicit_templates = bool(args.version or args.distribution)
    if args.preflight:
        ecosystem(args, root)
    else:
        defaults(args, root)
    registry = root / "repositories.toml"
    entries: dict[str, Plan] = {}
    plans: list[Plan] = []
    writes: list[tuple[Path, Plan]] = []
    for target in targets:
        options = copy(args)
        options.repository = target
        options.branch = branches.get(target, branches.get(""))
        local: Plan = {"adoption_branch": None, "adoption_revision": None}
        path = locate(root, options, local)
        if path and not options.branch:
            options.branch = local["adoption_branch"]
        try:
            plan = planner(root, options)
        except subprocess.CalledProcessError:
            if (
                not path
                or args.branch
                or args.checkout
                or args.adopt
                or args.apply
                or args.preflight
            ):
                raise
            options.branch = None
            plan = planner(root, options)
            local["checkout_warning"] = "Local branch unavailable remotely. Choose --branch"
        plan.update(local)
        plan["ecosystem_profile"] = args.ecosystem_profile
        plan["qualification_revision"] = plan["revision"]
        if path and (
            local["adoption_revision"] != plan["revision"]
            or local["adoption_branch"] != plan["branch"]
        ):
            if args.apply and (args.checkout or args.adopt):
                raise ValueError(f"{target}: checkout must match qualification branch and revision")
            plan["checkout_warning"] = (
                "Align the local branch and commit with qualification manually"
            )
            path = None
        plans.append(plan)
        if not args.preflight:
            entry = prepare(options, plan)
            if entry is not None:
                entries[target.split("/")[1]] = entry
            elif args.apply:
                raise ValueError(f"{target}: {plan['enrollment_blocker']}")
            if path:
                if plan["layout"] == "contract":
                    consumer.safe_inputs(path, "forge.toml", "ci/forge.lock")
                    if not (path / "forge.toml").is_file() or (path / "ci/forge.lock").exists():
                        raise ValueError("Shared consumer layout mismatch")
                    plan["audit"] = consumer.migrate(path)
                    if args.apply and (args.adopt or args.checkout):
                        writes.append((path, plan))
                    continue
                plan["audit"] = consumer.review(
                    path,
                    argparse.Namespace(
                        action="audit",
                        version=None,
                        distribution=None,
                        manifest_sha256=None,
                    ),
                )
            if args.version and args.manifest_sha256 and args.distribution:
                plan["release_pin"] = release_pin(args)
                plan["pin_source"] = args.pin_source
                plan["installed_runtime_version"] = getattr(args, "installed_runtime_version", None)
            else:
                missing = [
                    "--" + key.replace("_", "-")
                    for key in ("distribution", "version", "manifest_sha256")
                    if not getattr(args, key)
                ]
                plan["pin_required"] = "Supply " + ", ".join(missing)
                if getattr(args, "pin_error", None):
                    plan["pin_required"] += f" ({args.pin_error})"
            if path and (args.adopt or args.checkout or not args.apply):
                if "release_pin" in plan and "proposed_files" in plan:
                    if args.apply:
                        writes.append((path, plan))
                    else:
                        try:
                            plan["adoption"] = adopt(
                                path,
                                target,
                                plan["revision"],
                                plan["proposed_files"],
                                offline=args.offline,
                            )
                        except (OSError, ValueError, TypeError) as exc:
                            plan["checkout_warning"] = (
                                f"Review local adoption before applying: {exc}"
                            )
                elif args.apply:
                    raise ValueError(
                        "Checkout adoption requires independently trusted release pins"
                    )
    if args.apply or (registry.is_file() and entries and not args.preflight):
        try:
            delta, _ = propose(registry, entries)
            if not delta:
                for plan in plans:
                    plan["proposal_status"] = "already enrolled"
        except ValueError as exc:
            if args.apply:
                raise
            for plan in plans:
                plan["proposal_conflict"] = str(exc)
    status = 0
    if args.preflight or args.apply:
        for plan in plans:
            diagnostics: dict[str, str] = {}
            checks = preflight(
                root,
                plan["repository"],
                plan["revision"],
                use_gh_auth=args.use_gh_auth,
                diagnostics=diagnostics,
            )
            plan.update(
                preflight=checks,
                preflight_diagnostics=diagnostics,
                credential_source="developer" if args.use_gh_auth else "quality-token",
            )
            if not checks or not all(checks.values()):
                if args.apply:
                    raise ValueError(f"Credential preflight failed: {checks}")
                status = 1
    if args.apply:
        with ExitStack() as transaction:
            for path, plan in writes:
                if git(path, "branch", "--show-current") != plan["adoption_branch"]:
                    raise ValueError("Adoption branch changed during onboarding")
                if plan["layout"] == "contract":
                    verify_checkout(path, plan["repository"], plan["revision"])
                    consumer.safe_inputs(path, "forge.toml", "ci/forge.lock")
                    if not (path / "forge.toml").is_file() or (path / "ci/forge.lock").exists():
                        raise ValueError("Shared consumer layout changed")
                    plan["adoption"] = consumer.migrate(path, apply=True, transaction=transaction)
                    continue
                changes = adopt(
                    path,
                    plan["repository"],
                    plan["revision"],
                    plan["proposed_files"],
                    transaction=transaction,
                    offline=args.offline,
                )
                plan.update(
                    adoption=changes,
                    release_verified=True,
                    created_files=[key for key, state in changes.items() if state == "created"],
                )
            additions, created = propose(registry, entries, apply=True)
            transaction.pop_all()
        for plan in plans:
            plan["proposal_created"] = created
            if additions:
                plan["proposal"] = "repositories.toml.onboarding"
    if not explicit_templates:
        for plan in plans:
            if "proposed_files" in plan:
                plan["template_paths"] = sorted(plan.pop("proposed_files"))
    return (plans[0] if len(plans) == 1 else plans), status
