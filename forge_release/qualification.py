"""Discover reusable release qualification evidence without dispatching work."""

from forge_core.ecosystem import Record
from forge_release.discovery import ReleaseContext
from forge_release.evidence import require_historical_local, require_local, require_reusable
from forge_release.milestones import history
from forge_release.operations import gate, workflow_schema
from forge_release.provider import Provider, dispatch_inputs


def qualification_plan(
    provider: Provider,
    policy: Record,
    repository: str,
    branch: str,
    revision: str,
    *,
    context: ReleaseContext | None = None,
    historical_engine: str | None = None,
    approved: Record | None = None,
) -> Record:
    """Identify verified, running and missing gates in policy order."""
    if context is not None:
        context.require_match(repository, branch, revision, policy)
        required = context.contract["qualification"]
    else:
        required = policy.get("policy", {}).get("qualification", [])
        if policy.get("distribution") != repository:
            raise ValueError("Independent qualification requires a resolved contract")
    if not required:
        raise ValueError("Release requires an explicit qualification policy")
    if len(set(required)) != len(required):
        raise ValueError("Duplicate qualification workflows")
    try:
        if historical_engine is None:
            require_reusable(require_local(repository, revision))
        else:
            require_historical_local(repository, revision, historical_engine)
        local = "verified"
        reason = "Verified local release gate"
    except ValueError as exc:
        reason = str(exc)
        local = "required"
    prior: Record = {}
    if context is not None:
        binding = context.describe()
        for phase in ("qualification", "qualification-progress"):
            saved = history(phase, binding)
            if saved and saved["plan"]["source"] == branch:
                if saved["plan"]["qualification"] == required:
                    for name, run in zip(required, saved["runs"], strict=False):
                        prior[name] = (run, saved["plan"])
    if approved and "candidate_archive" in approved:
        workflow = approved["consumer_qualification"]["workflow"]
        prior[workflow] = (approved["candidate_archive"]["run_id"], approved)
    stages: list[Record] = []
    for workflow in required:
        stage: Record = {"workflow": workflow, "state": "required"}
        if workflow in prior:
            number, plan = prior[workflow]
            if type(number) is not int or number < 1:
                raise ValueError("Invalid saved qualification run")
            row = gate(provider, number, repository, revision, branch, workflow)
            if (
                row.get("workflow_id") != plan["workflows"][workflow]["id"]
                or row["repository"].get("id") != plan["repository_id"]
                or row["head_repository"].get("id") != plan["repository_id"]
            ):
                raise ValueError("Saved qualification identity changed")
            stages.append(dict(stage, state="verified", run_id=number))
            continue
        for row in provider.runs(branch, revision, workflow):
            if (
                row.get("head_sha") != revision
                or row.get("head_branch") != branch
                or row.get("repository", {}).get("full_name") != repository
                or row.get("head_repository", {}).get("full_name") != repository
                or row.get("path") != ".github/workflows/" + workflow
                or row.get("event") not in {"push", "workflow_dispatch"}
            ):
                continue
            if row.get("status") == "completed":
                if row.get("conclusion") != "success":
                    continue
                gate(provider, row["id"], repository, revision, branch, workflow)
                stage.update(state="verified", run_id=row["id"])
                break
            if stage["state"] == "required":
                stage.update(state="running", run_id=row["id"])
        if stage["state"] == "required":
            schema = workflow_schema(provider, workflow, revision)
            rules = schema["inputs"]
            supplied = {"request_id": "reserved", "expected_sha": revision}
            dispatch_inputs(rules, {k: v for k, v in supplied.items() if k in rules})
        stages.append(stage)
    return {"local": local, "local_reason": reason, "hosted": stages}
