"""Correlate independent certification with an immutable, verified publication."""

import argparse
from contextlib import closing
from pathlib import Path

from forge_core.ecosystem import Record
from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import submit
from forge_release.discovery import ReleaseContext
from forge_release.evidence import database, latest
from forge_release.milestones import history, save_phase
from forge_release.operations import approval, monitor, workflow_schema
from forge_release.product_publication import observe_product, publication_scope, verify_run
from forge_release.provider import GitHub
from forge_release.release_assets import positive, verify_assets
from forge_release.release_status import ReleaseStatus


def certify_product(
    provider: GitHub,
    args: argparse.Namespace,
    context: ReleaseContext,
    publication: Record,
    *,
    release: Record | None = None,
    display: ReleaseStatus | None = None,
) -> Record:
    """Dispatch once or reconcile only the exact version reservation."""
    if publication["publication"] != "publication-verified":
        return publication
    plan = publication["plan"]
    if any(plan[k] != v for k, v in context.describe().items()) or not plan["certification_ready"]:
        raise ValueError("Publication policy differs from certification candidate")
    spec = plan["certification"]
    workflow = spec["workflow"]
    key = ExecutionKey(
        "product-certification", plan["owner_id"], plan["repository_id"], plan["version"], "certify"
    )
    binding: Record = {
        "publication_run": publication["run_id"],
        "release_id": publication["release_id"],
        "provenance_sha256": publication["provenance"]["sha256"],
        "publication_request": publication["request"],
        "assets": publication["assets"],
    }
    previous = history("certification", plan)
    if previous and previous["binding"] != binding:
        raise ValueError("Certification evidence refers to a different publication")
    if previous and previous["state"] == "verified":
        return dict(publication, certification="verified", certification_run=previous["run_id"])
    if previous:
        token = previous["approval"]
    elif release is None:
        token = approval(
            args, dict(plan, operation="certify-existing", publication_evidence=binding)
        )
    else:
        token = approval(args, dict(release, operation="release", publish=True))
        if publication.get("release_approval") != token:
            raise ValueError("Publication lacks the current release approval")

    def save(state: str, correlation: str, number: int | None) -> None:
        save_phase(
            "certification",
            plan,
            binding=binding,
            state=state,
            request=correlation,
            run_id=number,
            approval=token,
        )

    def send(correlation: str) -> int:
        if previous:
            raise ValueError("Missing prior certification reservation")
        save("reserved", correlation, None)
        schema = workflow_schema(
            provider, workflow, plan["revision"], approved=plan["workflows"][workflow]
        )
        context.recheck(Path.cwd(), include_quality=True)
        identity = provider.identity()
        if (
            identity["id"] != plan["repository_id"]
            or identity["owner"]["id"] != plan["owner_id"]
            or not identity["permissions"]["push"]
            or provider.branch_revision(plan["target"]) != plan["revision"]
        ):
            raise ValueError("Certification target or identity changed")
        logical = dict(
            binding, revision=plan["revision"], version=plan["version"], request_id=correlation
        )
        inputs = {
            field: logical[role]
            if schema["inputs"][field].get("type") == "number"
            else str(logical[role])
            for role, field in spec["inputs"].items()
        }
        return positive(provider.dispatch(workflow, plan["target"], inputs))

    def find(correlation: str) -> list[int]:
        matches = []
        for row in provider.runs(plan["target"], plan["revision"], workflow):
            if row.get("display_title") == "Forge certification / " + correlation:
                verify_run(plan, row, positive(row["id"]), correlation, "certification")
                matches.append(row["id"])
        return matches

    with closing(database()) as db:
        store = SQLiteExecutionStore(db)
        prior = store.related(key)
        if prior and (not previous or prior[0][1] != previous["request"]):
            raise ValueError("Certification reservation needs inspection")
        if previous and not prior:
            raise ValueError("Missing certification reservation")
        result = submit(store, key, send, find)
    correlation, number = result.correlation, result.run_id
    if number is None:
        save("unresolved", correlation, None)
        return dict(
            publication,
            state="pending",
            certification="unresolved",
            recovery="Inspect the original certification request and resume release",
            certification_request=correlation,
        )
    row = provider.run(number)
    verify_run(plan, row, number, correlation, "certification")
    if row["status"] != "completed":
        save("running", correlation, number)
        monitor(
            provider,
            context.repository,
            [number],
            context.revision,
            args.timeout,
            args.json,
            display=display,
        )
        row = provider.run(number)
        verify_run(plan, row, number, correlation, "certification")
    state = "pending"
    if row["status"] == "completed":
        state = "failed"
        jobs = [j for j in provider.jobs(number) if j["name"] == spec["job"]]
        if (
            row["conclusion"] == "success"
            and len(jobs) == 1
            and jobs[0]["run_id"] == number
            and jobs[0]["status"] == "completed"
            and jobs[0]["conclusion"] == "success"
        ):
            verified = verify_assets(provider, plan, publication["run_id"], publication["request"])
            if any(publication[k] != v for k, v in verified.items()):
                raise ValueError("Published artifacts changed during certification")
            final = provider.run(number)
            verify_run(plan, final, number, correlation, "certification")
            if (
                final["status"] != "completed"
                or final["conclusion"] != "success"
                or provider.definition(final["path"], plan["revision"])["definition_sha"]
                != plan["workflows"][workflow]["definition_sha"]
            ):
                raise ValueError("Certification identity changed during artifact verification")
            state = "verified"
    save(state, correlation, number)
    result_data = dict(
        publication,
        state=state,
        certification=state,
        certification_run=number,
        certification_request=correlation,
    )
    if state != "verified":
        result_data["recovery"] = (
            "Inspect the original certification run. Resume release to observe without resubmitting."
        )
    return result_data


def resume_product(
    provider: GitHub, args: argparse.Namespace, context: ReleaseContext
) -> Record | None:
    """Prior publication takes precedence over new integration or dispatch."""
    saved = latest("product-approval", publication_scope(context.repository, context.version))
    if not saved:
        return None
    if any(saved["plan"][k] != v for k, v in context.describe().items()):
        raise ValueError("Existing publication belongs to another release candidate")
    published = observe_product(provider, context.version, args.timeout, args.json)
    return certify_product(provider, args, context, published)
