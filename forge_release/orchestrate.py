"""Execute missing release qualification and integrate the exact approved source."""

import argparse
import tomllib
from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.evidence import checkout, require_local, validate
from forge_release.operations import ApprovalRequired, approval, gate, monitor, submit_workflow
from forge_release.preflight import preflight
from forge_release.provider import GitHub
from forge_release.qualification import qualification_plan


def qualify_and_integrate(
    provider: GitHub, args: argparse.Namespace, policy: Record
) -> Record:
    """Reuse exact evidence and stop on uncertain or failed hosted operations."""
    repo, branch, sha = args.repository, args.branch, args.revision
    if checkout(Path.cwd()) != sha:
        raise ValueError("Checkout differs from release revision")
    plan = preflight(provider, policy, branch, sha)
    target, previous = plan["target"], plan["target_revision"]
    required = policy.get("policy", {}).get("qualification", [])
    version = tomllib.loads((Path.cwd() / "pyproject.toml").read_text())["project"]["version"]
    publishing = args.action == "release"
    if publishing:
        from forge_release.provider import request as github_request

        if target != "main":
            raise ValueError("Hosted publication requires main")
        if github_request(f"{provider.base}/git/matching-refs/tags/v{version}"):
            raise ValueError("Existing or overlapping release tag; inspect publication recovery")
    approval(args, dict(plan, qualification=required, version=version, publish=publishing))
    evidence = qualification_plan(provider, policy, repo, branch, sha)
    if evidence["local"] != "verified" and validate(Path.cwd(), repo):
        return {"state": "failed", "stage": "local qualification"}
    require_local(repo, sha)
    numbers: list[int] = []
    for stage in evidence["hosted"]:
        workflow = stage["workflow"]
        if stage["state"] == "required":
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
            observed = monitor(provider, repo, [number], sha, args.timeout, args.json)
            if observed["state"] != "verified":
                return dict(observed, stage=workflow)
        gate(provider, number, repo, sha, branch, workflow)
        numbers.append(number)
    require_local(repo, sha)
    if checkout(Path.cwd()) != sha:
        raise ValueError("Checkout changed during qualification")
    if provider.revision(branch) != sha or provider.revision(target) != previous:
        raise ValueError("Source or target moved after release approval")
    if previous != sha:
        provider.integrate(target, sha)
    if provider.revision(target) != sha:
        raise ValueError("Integration not confirmed")
    if publishing:
        from forge_release.publication import publish_hosted

        return publish_hosted(provider, sha, version, args.timeout, args.json)
    return {"state": "verified", "integrated": target, "revision": sha, "runs": numbers}
