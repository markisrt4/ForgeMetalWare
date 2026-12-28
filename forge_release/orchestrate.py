"""Execute missing release qualification and integrate the exact approved source."""

import argparse
from contextlib import nullcontext
from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.discovery import BUILTIN, ReleaseContext, resolve
from forge_release.evidence import checkout, require_local, validate
from forge_release.operations import ApprovalRequired, approval, gate, monitor, submit_workflow
from forge_release.preflight import preflight
from forge_release.provider import GitHub
from forge_release.qualification import qualification_plan
from forge_release.release_status import ReleaseStatus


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
    if context.contract_source != BUILTIN:
        raise ValueError("Independent products support discovery only")
    plan = preflight(provider, policy, branch, sha, context=context)
    target, previous = plan["target"], plan["target_revision"]
    required = context.contract["qualification"]
    version = context.version
    publishing = args.action == "release"
    if publishing:
        from forge_release.provider import request as github_request

        if target != "main":
            raise ValueError("Hosted publication requires main")
        if github_request(f"{provider.base}/git/matching-refs/tags/v{version}"):
            from forge_release.publication import observe_publication

            return observe_publication(provider, sha, version, args.timeout, args.json)
    approval(args, dict(plan, qualification=required, version=version, publish=publishing))
    context.recheck(Path.cwd())
    evidence = qualification_plan(provider, policy, repo, branch, sha, context=context)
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
            display.mark("package-release.yml", "WAIT")
    with display.lifecycle() if display else nullcontext():
        if evidence["local"] != "verified":
            if display:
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
        require_local(repo, sha)
        if display:
            display.mark(
                "Local qualification", "CACHED PASS" if evidence["local"] == "verified" else "PASS"
            )
        numbers: list[int] = []
        for stage in evidence["hosted"]:
            workflow = stage["workflow"]
            if display and stage["state"] != "verified":
                display.mark(workflow, "RUN")
                display.announce()
            if stage["state"] == "required":
                context.recheck(Path.cwd())
                request = argparse.Namespace(
                    **dict(vars(args), action="dispatch", workflow=workflow, input=[], approve=None)
                )
                try:
                    submission = submit_workflow(provider, request)
                except ApprovalRequired as exc:
                    if not exc.token:
                        raise
                    request.approve = exc.token
                    submission = submit_workflow(provider, request)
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
            if display:
                display.mark(workflow, "CACHED PASS" if stage["state"] == "verified" else "PASS")
        require_local(repo, sha)
        if checkout(Path.cwd()) != sha:
            raise ValueError("Checkout changed during qualification")
        context.recheck(Path.cwd())
        if provider.revision(branch) != sha or provider.revision(target) != previous:
            raise ValueError("Source or target moved after release approval")
        if display:
            display.mark(f"{target} integration", "RUN")
            display.announce()
        if previous != sha:
            provider.integrate(target, sha)
        if provider.revision(target) != sha:
            raise ValueError("Integration not confirmed")
        if display:
            display.mark(f"{target} integration", "PASS")
        if publishing:
            from forge_release.publication import publish_hosted

            if display:
                display.mark("package-release.yml", "RUN")
                display.announce()
            context.recheck(Path.cwd())
            result = publish_hosted(
                provider, sha, version, args.timeout, args.json, display=display
            )
            if display and result["state"] == "verified":
                display.mark("package-release.yml", "PASS")
                display.announce()
            return dict(result, qualification_runs=numbers, integrated=target)
        if display:
            display.announce()
        return {"state": "verified", "integrated": target, "revision": sha, "runs": numbers}
