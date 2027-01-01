"""One bounded, restartable release interaction for the console and both dashboards."""

import argparse
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from forge_core.ecosystem import Record
from forge_core.lifecycle import release_outcome
from forge_core.quality_environment import quality_python
from forge_core.redaction import sanitize
from forge_core.repository_lock import repository_writer
from forge_release.candidate_prepare import prepare_candidate, recover_candidate
from forge_release.consumer_view import ConsumerView
from forge_release.discovery import BUILTIN, ReleaseContext, command_policy, resolve
from forge_release.evidence import fingerprint, latest, record
from forge_release.hosted_readiness import PrerequisiteError
from forge_release.hosted_setup import remediate
from forge_release.operations import ApprovalRequired
from forge_release.profile_setup import dashboard_profile, interactive, session_profile
from forge_release.release_assets import positive
from forge_release.release_status import ReleaseStatus
from forge_release.session_progress import Progress

MAX_CHALLENGES = 8


def reconcile_environment(root: Path, context: ReleaseContext) -> ReleaseContext:
    """Refresh the dedicated DevCore environment after a candidate transition."""
    if context.contract_source != BUILTIN:
        return context
    bootstrap = root / "forge_ci/bootstrap.py"
    if not bootstrap.is_file():
        return context
    python = quality_python(root)
    check = [str(python), "-I", "-m", "forge_ci.environment_health", "--require-baseline"]
    context.recheck(root)
    try:
        if subprocess.run(check, cwd=root, check=False).returncode:
            base = getattr(sys, "_base_executable", sys.executable)
            subprocess.run([base, "-m", "forge_ci.bootstrap"], cwd=root, check=True)
            subprocess.run(check, cwd=root, check=True)
    except subprocess.SubprocessError as exc:
        raise ValueError("Candidate environment reconciliation failed") from exc
    current = resolve(root, context.override, context.repository)
    current.verify_files(root)
    if current != context and (
        current.engine_version != context.version
        or replace(current, engine_version=context.engine_version) != context
    ):
        raise ValueError("Release policy or checkout changed; review a fresh plan")
    return current


def run_session(
    args: argparse.Namespace,
    execute: Callable[[argparse.Namespace], Record],
    prompt: Callable[[str], str] = input,
) -> Record | None:
    """Replay only an identical challenge in a matching interactive session."""
    with repository_writer(Path.cwd()) as acquired:
        if not acquired:
            raise ValueError("Release deferred while another repository writer is active")
        return _run_session(args, execute, prompt)


def _run_session(
    args: argparse.Namespace,
    execute: Callable[[argparse.Namespace], Record],
    prompt: Callable[[str], str],
) -> Record | None:
    started = time.monotonic()
    root = Path.cwd()
    guided = interactive(args)
    if guided and not dashboard_profile(args, root):
        return None
    request = argparse.Namespace(**dict(vars(args), action="release"))
    if not guided:
        from forge_release.discovery import origin

        request.profile = session_profile(
            root, origin(root), request.profile, version=request.version, fresh=True
        )
    initial = resolve(root, request.profile, request.repository)
    initial.require_enrollment()
    if initial.contract_source != BUILTIN and "inputs" not in initial.contract["certification"]:
        raise ValueError(
            "Independent release requires mapped certification and the full release operation"
        )
    if request.version and request.version != initial.version:
        pending = latest(
            "candidate-publication",
            f"{initial.repository}@{request.version}",
            authenticated_only=True,
        )
        if pending.get("state") in {"authorized", "committed"}:
            if request.branch and request.branch != initial.source:
                raise ValueError("Requested source branch differs from the checkout")
            if request.revision and request.revision != initial.revision:
                raise ValueError("Requested revision differs from the checkout")
            recover_candidate(root, initial.repository, request.version)
            initial = resolve(root, request.profile, initial.repository)
            if initial.version != request.version:
                raise ValueError("Candidate recovery did not establish the requested version")
            request.branch = initial.source
            request.revision = initial.revision
            request.approve = None
    if request.version and request.version != initial.version:
        preparation = argparse.Namespace(
            **dict(vars(request), action="prepare-candidate", bump=None)
        )
        try:
            prepared = prepare_candidate(preparation, root, publish=True)
        except ApprovalRequired as challenge:
            if not guided or not challenge.token or not challenge.plan:
                raise
            review = sanitize(challenge.plan)
            if prompt(f"{review}\nApprove this exact operation? [y/N] ").strip().lower() != "y":
                return None
            preparation.approve = challenge.token
            prepared = prepare_candidate(preparation, root, publish=True)
        request.branch = prepared["branch"]
        request.revision = prepared["candidate_revision"]
        request.approve = None
    else:
        if request.branch and request.branch != initial.source:
            raise ValueError("Requested source branch differs from the checkout")
        if request.revision and request.revision != initial.revision:
            raise ValueError("Requested revision differs from the checkout")
        recover_candidate(root, initial.repository, initial.version)
    context, _ = command_policy(request, root, False)
    if context is None:
        raise ValueError("Missing release context")
    context.require_enrollment()
    reconciled = reconcile_environment(root, context)
    if reconciled != context:
        request.approve = None
        request.yes = False
    context = reconciled
    request.version = context.version
    request.profile = context.profile_name
    args.repository = context.repository
    scope = f"{context.repository}@{context.version}"
    binding = context.describe()
    saved = latest("release-session", scope, authenticated_only=True)
    request._routine = getattr(request, "yes", False) and request.approve is None
    matching = saved.get("binding") == binding
    if saved and (not matching or not saved.get("approval")):
        request._routine = False
    previous = saved.get("approval") if (guided or request._routine) and matching else None
    prior = latest("release-progress", scope, authenticated_only=True)
    resumed = prior.get("binding") == binding
    display = ReleaseStatus.create(args.json, context.repository, context.revision, context.version)
    progress = Progress(display, started, prior["progress"] if resumed else {})
    progress.consumers = ConsumerView(
        binding.get("consumer_qualification", {}).get("consumers", [])
    )
    progress.mark("Discovery", "PASS")
    try:
        result = _continue(request, execute, prompt, context, guided, previous, progress)
        if result is None:
            progress.state = "cancelled"
            progress.action = "Repeat release when ready to continue."
            return None
        return progress.finish(result)
    except (KeyboardInterrupt, EOFError) as exc:
        progress.state = "interrupted"
        progress.action = "Repeat release to reconcile existing work."
        args.release_progress = progress.report()
        if isinstance(exc, EOFError):
            raise ValueError("Input closed. Repeat release to reconcile existing work.") from None
        raise
    except (ValueError, OSError, KeyError, TypeError) as exc:
        progress.state = "blocked"
        if isinstance(exc, PrerequisiteError):
            progress.action = exc.finding["recommended_action"]
        elif isinstance(exc, ApprovalRequired):
            progress.action = "Review and explicitly authorize this operation."
        else:
            progress.action = "Resolve the reported blocker and repeat release."
        args.release_progress = progress.report()
        raise
    finally:
        record("release-progress", scope, {"binding": binding, "progress": progress.report()})


def _continue(
    request: argparse.Namespace,
    execute: Callable[[argparse.Namespace], Record],
    prompt: Callable[[str], str],
    context: ReleaseContext,
    guided: bool,
    previous: str | None,
    progress: Progress,
) -> Record | None:
    root = Path.cwd()
    scope = f"{context.repository}@{context.version}"
    binding = context.describe()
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
            progress.mark("Recovery" if request.action != "release" else "Prerequisites")
            with progress.operation():
                result = execute(argparse.Namespace(**vars(request)))
        except ApprovalRequired as challenge:
            progress.mark("Authorization")
            routine = (
                getattr(request, "_routine", False)
                and challenge.routine_release
                and not accepted
                and not corrections
                and previous in (None, challenge.token)
                and request.approve is None
            )
            request._routine = False
            if not (guided or routine) or not challenge.token or not challenge.plan:
                raise
            if challenge.token in accepted:
                raise ValueError("Repeated authorization challenge. Inspect the release receipt")
            if not routine and previous != challenge.token:
                review = sanitize(challenge.plan)
                if prompt(f"{review}\nApprove this exact operation? [y/N] ").strip().lower() != "y":
                    request.approve = None
                    checkpoint("cancelled")
                    return None
            previous = request._session_approval = challenge.token
            accepted.add(challenge.token)
            request.approve = challenge.token
            checkpoint("authorized")
            progress.mark("Authorization", "PASS")
        except PrerequisiteError as blocker:
            request._routine = False
            progress.mark("Prerequisites", "WAIT")
            progress.action = blocker.finding["recommended_action"]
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
