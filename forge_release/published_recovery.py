"""Read-only reconciliation when a product checkout lacks current dispatch authority."""

from pathlib import Path
from uuid import UUID

from forge_core.ecosystem import Record
from forge_release.certification_service import reconcile_certification
from forge_release.discovery import ReleaseContext
from forge_release.evidence import latest
from forge_release.milestones import history
from forge_release.product_publication import observe_run, publication_scope
from forge_release.provider import GitHub
from forge_release.readiness import workflow_plan
from forge_release.release_assets import positive, verify_assets
from forge_release.session_progress import stage
from forge_release.workflow_identity import candidate_runs


def discover_run(
    provider: GitHub, plan: Record, role: str, rows: list[Record]
) -> tuple[Record, str]:
    """Titles locate candidates. Live first-attempt tenant and workflow checks bind them."""
    if len(rows) != 1:
        raise ValueError(f"Expected one exact {role} dispatch")
    number = positive(rows[0]["id"])
    token = rows[0]["display_title"].removeprefix(f"Forge {role} / ")
    if str(UUID(token)) != token:
        raise ValueError("Invalid hosted correlation")
    return observe_run(provider, plan, number, token, role), token


def reconcile_published(provider: GitHub, context: ReleaseContext, saved: Record) -> Record:
    """Never infer mutation authority or certification inputs from a successful run."""
    context.require_enrollment()
    context.recheck(Path.cwd(), include_quality=True)
    remote = provider.identity()
    plan = dict(
        context.describe(),
        repository_id=positive(remote["id"]),
        owner_id=positive(remote["owner"]["id"]),
    )
    target = plan["target"]
    if (
        remote["full_name"] != context.repository
        or remote["default_branch"] != target
        or provider.branch_revision(target) != context.revision
    ):
        raise ValueError("Published recovery requires the exact integrated checkout")
    plan["workflows"] = workflow_plan(provider, context, target, context.revision)
    for role in ("publication", "certification"):
        if not plan["workflows"][plan[role]["workflow"]]["correlated"]:
            raise ValueError("Uncorrelated hosted release workflow")
    publication, token = discover_run(
        provider, plan, "publication", candidate_runs(provider, plan, "publication")
    )
    number = publication["id"]
    if saved and (
        any(
            saved["plan"][k] != plan[k]
            for k in (
                "repository",
                "repository_id",
                "owner_id",
                "revision",
                "tag",
                "contract_digest",
            )
        )
        or saved["request"] != token
        or saved.get("run_id") not in (None, number)
    ):
        raise ValueError("Hosted publication conflicts with the original request")
    result = dict(state="pending", run_id=number, stage="publication", read_only=True)
    if publication["status"] != "completed":
        return result
    if publication["conclusion"] != "success":
        raise ValueError("Published release has no successful publication run")
    assets = verify_assets(provider, plan, number, token)
    scope = publication_scope(context.repository, context.version)
    prior = latest("product-verified", scope)
    prior.pop("observed", None)
    if prior and prior != assets:
        raise ValueError("Previously verified release or asset identity changed")
    stage("Publication", "PASS")
    stage("Certification")
    result.update(assets, publication="publication-verified", stage="certification")
    candidates = candidate_runs(provider, plan, "certification")
    if not candidates:
        return dict(result, recovery="Restore original publication receipts before certification")
    row, request = discover_run(provider, plan, "certification", candidates)
    run = row["id"]
    actor = publication["actor"]["login"]
    if not actor or row["actor"]["login"] != actor or row["created_at"] < publication["updated_at"]:
        raise ValueError("Unrelated certification run")
    if any(
        "FORGE_CI_ACTOR" in w["requirements"].get("variables", [])
        for w in plan["workflows"].values()
    ):
        settings = provider.action_settings("variables", remote["owner"]["type"])
        if settings.get("FORGE_CI_ACTOR") != actor:
            raise ValueError("Release operator mismatch")

    def observe() -> Record:
        return observe_run(provider, plan, run, request, "certification")

    def verify() -> None:
        if (
            observe_run(provider, plan, number, token) != publication
            or provider.branch_revision(target) != context.revision
        ):
            raise ValueError("Publication changed during reconciliation")
        context.recheck(Path.cwd(), include_quality=True)

    checked = reconcile_certification(
        provider, run, (plan["certification"]["job"],), observe, verify
    )
    result.update(certification_run=run, hosted_certification=checked["state"])
    if checked["state"] != "verified":
        return dict(result, state=checked["state"])
    receipt = history("certification", plan)
    binding = dict(
        publication_run=number,
        release_id=assets["release_id"],
        provenance_sha256=assets["provenance"]["sha256"],
        publication_request=token,
        assets=assets["assets"],
    )
    if not receipt:
        return dict(result, recovery="Restore authenticated certification input evidence")
    if (
        receipt["binding"] != binding
        or receipt["request"] != request
        or receipt["run_id"] not in (None, run)
        or receipt["plan"]["workflows"] != plan["workflows"]
        or receipt["plan"]["repository_id"] != plan["repository_id"]
        or receipt["plan"]["owner_id"] != plan["owner_id"]
    ):
        raise ValueError("Certification evidence conflicts with hosted publication")
    return dict(result, state="verified", certification="verified")
