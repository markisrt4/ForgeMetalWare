"""Execute missing release qualification and integrate the exact approved source."""

import argparse
from contextlib import nullcontext
from pathlib import Path

from forge_core.ecosystem import Record
from forge_core.lifecycle import release_outcome
from forge_release.ancestry import ReconciliationRequired, reconcile
from forge_release.discovery import BUILTIN, ReleaseContext, resolve
from forge_release.evidence import checkout, require_local, validate
from forge_release.hosted_readiness import require_checks
from forge_release.milestones import history, save_phase
from forge_release.operations import ApprovalRequired, approval, gate, monitor, submit_workflow
from forge_release.preflight import ExistingTag, preflight, revalidate
from forge_release.provider import GitHub
from forge_release.qualification import qualification_plan
from forge_release.release_status import ReleaseStatus
from forge_release.session_progress import stage as progress_stage
from forge_release.workflow_identity import candidate_runs, require_run


def qualify_and_integrate(
    provider: GitHub,
    args: argparse.Namespace,
    policy: Record,
    *,
    context: ReleaseContext | None = None,
) -> Record:
    """Reuse exact evidence and stop on uncertain or failed hosted operations."""
    repo, branch, sha = args.repository, args.branch, args.revision
    if checkout(Path.cwd()) != sha:
        raise ValueError("Checkout differs from release revision")
    context = context or resolve(Path.cwd(), getattr(args, "profile", None), repo)
    independent = context.contract_source != BUILTIN
    if args.action == "release" and not independent:
        from forge_release.publication import resume_reserved

        reserved = resume_reserved(provider, context, args.timeout, args.json)
        if reserved is not None:
            return reserved
    if independent:
        from forge_release.product_certification import resume_product

        if args.action != "release" or "inputs" not in context.contract["certification"]:
            raise ValueError("Independent integration requires full release and certification")
        resumed = resume_product(provider, args, context)
        if resumed is not None:
            return resumed
    publishing = args.action == "release"
    version = context.version
    try:
        plan = preflight(provider, policy, branch, sha, context=context)
    except ReconciliationRequired:
        reconcile(Path.cwd(), args, context)
        raise
    except ExistingTag:
        if independent or not publishing:
            raise
        from forge_release.publication import observe_publication

        return observe_publication(provider, sha, version, args.timeout, args.json)
    if independent and not plan["execution_supported"]:
        raise ValueError("Independent publication and certification must both be ready")
    progress_stage("Prerequisites", "PASS")
    target, previous = plan["target"], plan["target_revision"]
    if publishing and previous == sha:
        existing = unclaimed_publication(provider, plan, independent)
        if existing:
            return existing
    evidence = qualification_plan(
        provider, policy, repo, branch, sha, context=context, approved=plan
    )
    # Keep the authorized pre-transition plan only for the exact observed fast-forward.
    completed = False
    if previous == sha and publishing:
        checkpoint = history("integration", plan) or history("qualification", plan)
        if checkpoint and dict(checkpoint["plan"], target_revision=sha, ahead=0) == plan:
            saved_token = checkpoint.get("approval")
            if saved_token and saved_token in {
                args.approve,
                getattr(args, "_session_approval", None),
            }:
                plan = checkpoint["plan"]
                completed = True
    progress_stage("Authorization")
    token = approval(args, dict(plan, operation=args.action, version=version, publish=publishing))
    progress_stage("Authorization", "PASS")
    context.recheck(Path.cwd())
    display = ReleaseStatus.create(args.json, repo, sha, version)
    if display:
        display.mark("Release readiness", "PASS")
        display.mark(
            "Local qualification", "CACHED PASS" if evidence["local"] == "verified" else "WAIT"
        )
        for stage in evidence["hosted"]:
            display.mark(
                stage["workflow"], "CACHED PASS" if stage["state"] == "verified" else "WAIT"
            )
        display.mark(f"{target} integration", "WAIT")
        if publishing:
            display.mark(plan["publication"]["workflow"], "WAIT")
    with display.lifecycle() if display else nullcontext():
        progress_stage("Local qualification")
        if evidence["local"] != "verified":
            if display:
                reason = evidence.get("local_reason", "No compatible receipt")
                display.qualification_detail = f"Revalidating | {reason}"
                display.mark("Local qualification", "RUN")
                display.announce()
            workers = getattr(args, "workers", None)
            status = (
                validate(Path.cwd(), repo, workers=workers, plain=True)
                if display
                else validate(Path.cwd(), repo, workers=workers)
                if workers is not None
                else validate(Path.cwd(), repo)
            )
            if status:
                if display:
                    display.mark("Local qualification", "FAIL")
                    display.announce()
                return {
                    "state": "failed",
                    "stage": "local qualification",
                    "revision": sha,
                    "exit_code": status,
                    "recovery": "Inspect the local transcript, correct the failed stage and repeat release.",
                    "error": f"Local qualification exited {status}; inspect Forge diagnostic logs",
                }
        receipt = require_local(repo, sha)
        source = receipt.get("derived_from") if isinstance(receipt, dict) else None
        reused = evidence["local"] == "verified" or bool(source)
        local_state = "CACHED PASS" if reused else "PASS"
        if display:
            if source:
                display.qualification_detail = f"Reused equivalent tree from {source[:12]}"
            elif reused:
                display.qualification_detail = "Reused authenticated exact revision"
            else:
                display.qualification_detail = "Fresh qualification passed"
            display.mark("Local qualification", local_state)
        progress_stage("Local qualification", local_state)
        progress_stage("Hosted qualification")
        numbers: list[int] = []
        for stage in evidence["hosted"]:
            workflow = stage["workflow"]
            if display and stage["state"] != "verified":
                display.mark(workflow, "RUN")
                display.announce()
            if stage["state"] == "required":
                refreshed = qualification_plan(
                    provider, policy, repo, branch, sha, context=context, approved=plan
                )
                stage = next(item for item in refreshed["hosted"] if item["workflow"] == workflow)
            if stage["state"] == "required":
                revalidate(provider, context, plan, integrated=completed)
                request = argparse.Namespace(
                    **dict(vars(args), action="dispatch", workflow=workflow, input=[], approve=None)
                )
                try:
                    submission = submit_workflow(
                        provider, request, approved_workflow=plan["workflows"][workflow]
                    )
                except ApprovalRequired as exc:
                    if not exc.token:
                        raise
                    request.approve = exc.token
                    submission = submit_workflow(
                        provider, request, approved_workflow=plan["workflows"][workflow]
                    )
                if submission["state"] != "confirmed":
                    return dict(submission, stage=workflow)
                number = int(submission["run_id"])
            else:
                number = int(stage["run_id"])
            if stage["state"] != "verified":
                observed = monitor(
                    provider, repo, [number], sha, args.timeout, args.json, display=display
                )
                if observed["state"] != "verified":
                    return dict(observed, stage=workflow)
            gate(provider, number, repo, sha, branch, workflow)
            numbers.append(number)
            if publishing:
                save_phase("qualification-progress", plan, approval=token, runs=numbers)
            if display:
                display.mark(workflow, "CACHED PASS" if stage["state"] == "verified" else "PASS")
        require_local(repo, sha)
        if checkout(Path.cwd()) != sha:
            raise ValueError("Checkout changed during qualification")
        for workflow, number in zip(plan["qualification"], numbers, strict=True):
            gate(provider, number, repo, sha, branch, workflow)
        save_phase("qualification", plan, approval=token, runs=numbers)
        progress_stage("Hosted qualification", "PASS")
        if "consumer_qualification" in plan:
            from forge_release.downstream import check_consumers

            revalidate(provider, context, plan, integrated=completed)
            downstream = check_consumers(provider, plan)
            if downstream.get("state") == "failed":
                return downstream
            require_local(repo, sha)
        revalidate(provider, context, plan, integrated=completed)
        if display:
            display.mark(f"{target} integration", "RUN")
            display.announce()
        progress_stage("Integration")
        if previous != sha:
            require_checks(provider, plan)
            if (
                provider.branch_revision(branch) != sha
                or provider.branch_revision(target) != previous
            ):
                raise ValueError("Source or target moved before integration")
            if independent:
                provider.guarded_ref(target, previous, sha)
            else:
                provider.integrate(target, sha)
        if provider.branch_revision(target) != sha:
            raise ValueError("Integration not confirmed")
        save_phase("integration", plan, approval=token, runs=numbers)
        progress_stage("Integration", "PASS")
        if display:
            display.mark(f"{target} integration", "PASS")
        if publishing:
            revalidate(provider, context, plan, integrated=True)
            result = publish_and_certify(provider, args, context, plan, display)
            return dict(result, qualification_runs=numbers, integrated=target)
        if display:
            display.announce()
        return {"state": "verified", "integrated": target, "revision": sha, "runs": numbers}


def publish_and_certify(
    provider: GitHub,
    args: argparse.Namespace,
    context: ReleaseContext,
    plan: Record,
    display: ReleaseStatus | None,
) -> Record:
    """Execute the integrated plan with either embedded or separate certification."""
    progress_stage("Publication")
    workflow = plan["publication"]["workflow"]
    certification = plan["certification"]["workflow"]
    existing = unclaimed_publication(provider, plan, context.contract_source != BUILTIN)
    if existing:
        return existing
    if display:
        display.mark(workflow, "RUN")
        display.announce()
    if context.contract_source == BUILTIN:
        from forge_release.publication import publish_hosted

        result = publish_hosted(
            provider,
            context.revision,
            context.version,
            args.timeout,
            args.json,
            display=display,
            approved_workflow=plan["workflows"][workflow],
        )
    else:
        from forge_release.product_certification import certify_product
        from forge_release.product_publication import publish_product

        result = publish_product(args, release=plan, display=display)
        if result.get("publication") == "publication-verified":
            if display:
                display.mark(workflow, "PASS")
                display.mark(certification, "RUN")
            result = certify_product(provider, args, context, result, release=plan, display=display)
            workflow = certification
    if display:
        state = result["state"]
        stage = release_outcome(state).stage if state in {"verified", "failed"} else "WAIT"
        display.mark(workflow, stage)
        display.announce()
    return result


def unclaimed_publication(provider: GitHub, plan: Record, independent: bool) -> Record | None:
    """Identify an unreserved dispatch without adopting its authority or replaying it."""
    rows = candidate_runs(provider, plan, "publication")
    if not independent:
        # DevCore also uses this workflow for nonpublishing package checks.
        rows = [row for row in rows if row["status"] != "completed"]
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("Ambiguous hosted publication history")
    workflow = plan["publication"]["workflow"]
    number = rows[0]["id"]
    row = provider.run(number)
    require_run(
        row,
        number,
        workflow,
        plan["target"],
        repository=plan["repository"],
        repository_id=plan["repository_id"],
        owner_id=plan["owner_id"],
        revision=plan["revision"],
        workflow_id=plan["workflows"][workflow]["id"],
    )
    return {
        "state": "conflict" if row["status"] == "completed" else "pending",
        "run_id": number,
        "stage": "publication",
        "recovery": "Restore the original reservation and repeat release. Do not republish.",
    }
