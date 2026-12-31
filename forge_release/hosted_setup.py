"""Explicit, create-only dashboard configuration, separate from release approval."""

import argparse
from collections.abc import Callable
from pathlib import Path

from forge_core.ecosystem import Record
from forge_core.redaction import sanitize
from forge_release.discovery import resolve
from forge_release.evidence import fingerprint
from forge_release.hosted_readiness import PrerequisiteError
from forge_release.operations import authorization
from forge_release.preflight import preflight
from forge_release.profile_setup import interactive
from forge_release.provider import GitHub, request


def configure_actor(args: argparse.Namespace, approved: str) -> None:
    """Recompute the proposed change, create once, then verify through fresh reads."""
    root = Path.cwd()
    context = resolve(root, args.profile, args.repository)
    provider = GitHub(context.repository)

    def inspect() -> Record:
        return preflight(
            provider, context.policy, context.source, context.revision, context=context
        )

    try:
        inspect()
    except PrerequisiteError as blocker:
        proposal = blocker.proposal
        if (
            not proposal
            or proposal["variable"] != "FORGE_CI_ACTOR"
            or authorization("configure-actor", context.repository, proposal) != approved
        ):
            raise ValueError("Hosted prerequisites changed during review") from None
    else:
        raise ValueError("The missing setting changed during review. Inspect before continuing")
    context.recheck(root, include_quality=True)
    identity = provider.identity()
    if (
        identity["id"] != proposal["repository_id"]
        or identity["owner"]["id"] != proposal["owner_id"]
        or identity["permissions"].get("admin") is not True
        or request("user")["login"] != proposal["operator"]
    ):
        raise ValueError("Operator or repository changed before configuration")
    try:
        request(
            provider.base + "/actions/variables",
            {"name": "FORGE_CI_ACTOR", "value": proposal["operator"]},
        )
    except OSError:
        # A lost response is ambiguous. Never replay a write.
        pass
    verified = inspect()
    if (
        verified["repository_id"] != proposal["repository_id"]
        or verified["owner_id"] != proposal["owner_id"]
        or verified["target_revision"] != proposal["target_revision"]
        or verified["hosted"]["operator"] != proposal["operator"]
        or fingerprint(verified["hosted"]) != proposal["prerequisites"]
        or fingerprint(verified["workflows"]) != proposal["workflows"]
    ):
        raise ValueError("Review the changed hosted configuration before release")


def guided_release(
    args: argparse.Namespace,
    execute: Callable[[argparse.Namespace], Record],
    prompt: Callable[[str], str],
) -> Record | None:
    """Return to the ordinary release challenge only after a fresh readiness pass."""
    for _ in range(8):
        try:
            return execute(args)
        except PrerequisiteError as blocker:
            if not interactive(args) or args.action != "release":
                raise
            if not remediate(args, blocker, prompt):
                return None
    raise ValueError("Prerequisite review limit reached")


def remediate(
    args: argparse.Namespace, blocker: PrerequisiteError, prompt: Callable[[str], str]
) -> bool:
    """Handle a single configuration decision independently of release approval."""
    message = sanitize(str(blocker))
    proposal = blocker.proposal
    if proposal:
        token = authorization("configure-actor", args.repository, proposal)
        distribution = proposal.get("distribution")
        destination = f"Distribution {distribution['repository']}\n" if distribution else ""
        review = (
            f"{message}\nRepository {args.repository} (ID {proposal['repository_id']})\n"
            f"Candidate {proposal['revision']}\n{destination}"
            f"Create FORGE_CI_ACTOR and authorize {proposal['operator']} as the "
            "release operator for this repository? [y/N] "
        )
        if prompt(review).strip().lower() != "y":
            return False
        configure_actor(args, token)
    elif (
        prompt(f"{message}\nRecheck after external correction? [y/N] ").strip().lower()
        != "y"
    ):
        return False
    return True
