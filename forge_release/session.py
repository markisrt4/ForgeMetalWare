"""One bounded, restartable release interaction for the console and both dashboards."""

import argparse
from collections.abc import Callable
from pathlib import Path

from forge_core.ecosystem import Record
from forge_core.lifecycle import release_outcome
from forge_core.redaction import sanitize
from forge_release.discovery import BUILTIN, command_policy
from forge_release.evidence import fingerprint, latest, record
from forge_release.hosted_readiness import PrerequisiteError
from forge_release.hosted_setup import remediate
from forge_release.operations import ApprovalRequired
from forge_release.profile_setup import dashboard_profile, interactive
from forge_release.release_assets import positive

MAX_CHALLENGES = 8


def run_session(
    args: argparse.Namespace,
    execute: Callable[[argparse.Namespace], Record],
    prompt: Callable[[str], str] = input,
) -> Record | None:
    """Replay only an identical challenge in a matching interactive session."""
    root = Path.cwd()
    guided = interactive(args)
    if guided and not dashboard_profile(args, root):
        return None
    request = argparse.Namespace(**dict(vars(args), action="release"))
    context, _ = command_policy(request, root, False)
    if context is None:
        raise ValueError("Missing release context")
    context.require_enrollment()
    request.version = context.version
    request.profile = context.profile_name
    args.repository = context.repository
    scope = f"{context.repository}@{context.version}"
    binding = context.describe()
    saved = latest("release-session", scope, authenticated_only=True)
    previous = saved.get("approval") if guided and saved.get("binding") == binding else None
    request._session_approval = previous
    accepted: set[str] = set()
    corrections: set[str] = set()

    def checkpoint(state: str, **details: object) -> None:
        record(
            "release-session",
            scope,
            dict(
                binding=binding,
                state=state,
                approval=request.approve if request.approve in accepted else None,
                **details,
            ),
        )

    for _ in range(MAX_CHALLENGES):
        context.recheck(root, include_quality=True)
        try:
            result = execute(argparse.Namespace(**vars(request)))
        except ApprovalRequired as challenge:
            if not guided or not challenge.token or not challenge.plan:
                raise
            if challenge.token in accepted:
                raise ValueError("Repeated authorization challenge. Inspect the release receipt")
            if previous != challenge.token:
                review = sanitize(challenge.plan)
                if prompt(f"{review}\nApprove this exact operation? [y/N] ").strip().lower() != "y":
                    request.approve = None
                    checkpoint("cancelled")
                    return None
            previous = request._session_approval = challenge.token
            accepted.add(challenge.token)
            request.approve = challenge.token
            checkpoint("authorized")
        except PrerequisiteError as blocker:
            if not guided:
                raise
            if blocker.proposal:
                change = fingerprint(blocker.proposal)
                if change in corrections:
                    raise ValueError("Correction remains unverified. Inspect hosted settings")
                corrections.add(change)
            try:
                if not remediate(request, blocker, prompt):
                    return None
            except PrerequisiteError as remaining:
                if not blocker.proposal or remaining.proposal == blocker.proposal:
                    raise
                # Read the next finding afresh. Never replay the previous write.
                continue
        else:
            state = result.get("state", "unknown")
            if guided and context.contract_source != BUILTIN:
                if (
                    request.action == "release"
                    and result.get("publication") == "publication-failed"
                    and result.get("conclusion") == "failure"
                    and not result.get("retry_run")
                ):
                    request.action = "publish-only"
                    request.retry_run = positive(result["run_id"])
                    request.approve = None
                    continue
                if request.action == "publish-only" and state == "verified":
                    request.action = "release"
                    request.retry_run = request.approve = None
                    continue
            if guided and context.contract_source == BUILTIN and state == "failed":
                if (
                    request.action == "release"
                    and result.get("publish") == "verified"
                    and result.get("certify") == "unverified"
                ):
                    request.action = "resume-certification"
                    request.run = [positive(result["run_id"])]
                    request.branch = request.revision = request.workflow = ""
                    request.input = []
                    request.retry_run = request.approve = None
                    continue
                if (
                    request.action == "resume-certification"
                    and request.retry_run is None
                    and result.get("certification") == "failed"
                ):
                    request.retry_run = positive(result["run_id"])
                    request.approve = None
                    continue
            outcome = release_outcome(state)
            if state == "verified":
                request.approve = None
            checkpoint(
                state,
                run_id=result.get("run_id"),
                certification_run=result.get("certification_run"),
                stage=result.get("stage"),
                exit_code=outcome.status,
            )
            return result
    raise ValueError("Release challenge limit reached. Inspect the saved session")
