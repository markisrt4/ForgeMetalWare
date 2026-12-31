"""Correlate independent certification with an immutable, verified publication."""

import argparse
from contextlib import closing
from pathlib import Path

from forge_core.ecosystem import Record
from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import submit
from forge_release.certification_service import reconcile_certification
from forge_release.discovery import ReleaseContext
from forge_release.evidence import database, latest
from forge_release.milestones import history, save_phase
from forge_release.operations import approval, monitor, workflow_schema
from forge_release.preflight import verify_dispatch_access
from forge_release.product_publication import (
    observe_product,
    observe_run,
    publication_scope,
)
from forge_release.provider import GitHub
from forge_release.published_recovery import reconcile_published
from forge_release.release_assets import positive, verify_assets
from forge_release.release_status import ReleaseStatus
from forge_release.session_progress import stage as progress_stage
from forge_release.workflow_identity import candidate_runs, correlated_runs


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
    progress_stage("Publication", "PASS")
    progress_stage("Certification")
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
    if args.action == "resume-certification" and not previous:
        raise ValueError("No certification reservation to resume. Use release for first approval")
    if previous and previous["binding"] != binding:
        raise ValueError("Certification evidence refers to a different publication")
    if not previous:
        if candidate_runs(provider, plan, "certification"):
            return reconcile_published(provider, context, publication)
        verify_dispatch_access(provider, context, plan)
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
        verify_dispatch_access(provider, context, plan)
        if provider.branch_revision(plan["target"]) != plan["revision"]:
            raise ValueError("Certification target changed")
        logical = dict(
            binding, revision=plan["revision"], version=plan["version"], request_id=correlation
        )
        inputs = {
            field: logical[role]
            if schema["inputs"][field].get("type") == "number"
            else str(logical[role])
            for role, field in spec["inputs"].items()
        }
        if candidate_runs(provider, plan, "certification"):
            raise ValueError("Certification already started. Reconcile the existing request")
        return positive(provider.dispatch(workflow, plan["target"], inputs))

    def find(correlation: str) -> list[int]:
        return correlated_runs(provider, plan, "certification", correlation)

    with closing(database()) as db:
        store = SQLiteExecutionStore(db)
        prior = store.related(key)
        if prior and (
            len(prior) != 1
            or not previous
            or prior[0][0] != key
            or prior[0][1] != previous["request"]
            or (previous["run_id"] is not None and previous["run_id"] != prior[0][2])
        ):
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

    def observe() -> Record:
        return observe_run(provider, plan, positive(number), correlation, "certification")

    def verify() -> None:
        verified = verify_assets(provider, plan, publication["run_id"], publication["request"])
        if any(publication[k] != v for k, v in verified.items()):
            raise ValueError("Published artifacts changed during certification")
        path = ".github/workflows/" + workflow
        definition = provider.definition(path, plan["revision"])
        if definition["definition_sha"] != plan["workflows"][workflow]["definition_sha"]:
            raise ValueError("Certification workflow differs from approval")

    row = observe()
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
    observed = reconcile_certification(provider, number, (spec["job"],), observe, verify)
    state = observed["state"]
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
    context.require_enrollment()
    plan = context.describe()
    if not saved or any(saved["plan"][k] != v for k, v in plan.items()):
        if args.action == "release" and any(
            r["tag_name"] == plan["tag"] and r.get("published_at") and not r.get("draft")
            for r in provider.releases()
        ):
            progress_stage("Recovery")
            return reconcile_published(provider, context, saved)
        if not saved:
            return None
        raise ValueError("Existing publication belongs to another release candidate")
    progress_stage("Recovery")
    published = observe_product(provider, context.version, args.timeout, args.json)
    if args.action == "resume-certification" and published.get("run_id") != args.run[0]:
        raise ValueError("Original publication run differs from requested recovery")
    release = None
    previous = getattr(args, "_session_approval", None)
    if (
        previous
        and previous == saved.get("release_approval")
        and args.action == "release"
        and not history("certification", plan)
    ):
        integrated = history("integration", plan)
        if integrated.get("approval") == previous and saved["plan"] == dict(
            integrated["plan"],
            operation="publish-only",
            qualification_runs=integrated["runs"],
            target_revision=context.revision,
            ahead=0,
        ):
            release = integrated["plan"]
    return certify_product(provider, args, context, published, release=release)
