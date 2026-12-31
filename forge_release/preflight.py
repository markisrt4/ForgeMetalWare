"""Read-only release readiness checks before expensive qualification."""

from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from forge_core.ecosystem import Record
from forge_core.persistence import ExecutionKey
from forge_core.quality_environment import repository_language
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_release.ancestry import ReconciliationRequired
from forge_release.discovery import BUILTIN, ReleaseContext, resolve
from forge_release.evidence import adapters, checkout, existing_database
from forge_release.hosted_readiness import PrerequisiteError, hosted_plan, inspecting
from forge_release.provider import GitHub, request
from forge_release.publication import publication_key
from forge_release.readiness import release_steps, workflow_plan
from forge_release.registry import release_targets
from forge_release.release_pins import verify_pins


class ExistingTag(ValueError):
    """Only a previously recorded DevCore publication can resume from this state."""


def devcore_readiness(provider: GitHub, context: ReleaseContext, identity: Record) -> None:
    """Check the existing adapter's dispatch guard and outstanding reservations."""
    if context.contract["target"] != "main" or identity["default_branch"] != "main":
        raise ValueError("Hosted DevCore publication requires main")
    connection = existing_database()
    if connection is not None:
        with closing(connection) as db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='forge_executions_v1'"
            ).fetchone():
                key = ExecutionKey(
                    "hosted-release",
                    identity["owner"]["id"],
                    identity["id"],
                    context.version,
                    "publish",
                    context.revision,
                )
                publication_key(SQLiteExecutionStore(db), provider, key)


def preflight(
    provider: GitHub,
    policy: Record,
    branch: str,
    revision: str,
    *,
    context: ReleaseContext | None = None,
    publication_retry: tuple[str, int] | None = None,
) -> Record:
    """Resolve stable approval inputs separately from volatile qualification progress."""
    root = Path.cwd()
    context = context or resolve(root, expected=provider.repository)
    context.require_match(provider.repository, branch, revision, policy)
    context.recheck(root, include_quality=True)
    if checkout(root) != revision:
        raise ValueError("Checkout differs from requested release revision")
    target = context.contract["target"]
    with inspecting("Repository access"):
        identity = provider.identity()
    if identity["full_name"] != context.repository or any(
        type(n) is not int or n <= 0 for n in (identity["id"], identity["owner"]["id"])
    ):
        raise ValueError("Hosted repository identity mismatch")
    if type(identity.get("permissions", {}).get("push")) is not bool:
        raise PrerequisiteError(
            "Repository push permission", "unverifiable", "Check account access"
        )
    if (
        identity.get("permissions", {}).get("push") is not True
        or identity.get("archived")
        or identity.get("disabled")
    ):
        raise PrerequisiteError(
            "Repository push permission", "blocked", "Review repository status and operator access"
        )
    if not branch or not revision or provider.branch_revision(branch) != revision:
        raise ReconciliationRequired("Source branch is missing or has moved")
    previous = provider.branch_revision(target)
    plan = context.binding(previous)
    comparison = request(f"{provider.base}/compare/{previous}...{revision}")
    if comparison.get("status") != ("identical" if previous == revision else "ahead"):
        raise ReconciliationRequired(
            f"Cannot fast-forward {target}: "
            f"{comparison.get('behind_by', '?')} target-only commits; "
            "reconcile the source branch before qualification"
        )
    tag = plan["tag"]
    refs = request(f"{provider.base}/git/matching-refs/tags/{quote(tag, safe='/')}")
    if not isinstance(refs, list):
        raise ValueError("Cannot verify existing tags")  # noqa: TRY004 - invalid hosted data
    if any(ref["ref"] == f"refs/tags/{tag}" for ref in refs):
        raise ExistingTag(f"Existing release tag {tag}")
    builtin = context.contract_source == BUILTIN
    if refs or any(row["tag_name"] == tag for row in provider.releases()):
        raise ValueError(f"Publication conflict for {tag}")
    default_branch = identity["default_branch"]
    default_revision = (
        previous if default_branch == target else provider.branch_revision(default_branch)
    )
    workflows = workflow_plan(provider, context, default_branch, default_revision)
    publication_available = builtin or (
        workflows[plan["publication"]["workflow"]]["correlated"]
        and not plan["downstream"]
        and not any(
            asset["file"].casefold() in {"sha256sums", "forge-provenance.json"}
            for asset in plan["artifacts"]
        )
    )
    certification_ready = builtin or (
        "inputs" in plan["certification"]
        and workflows[plan["certification"]["workflow"]].get("correlated") is True
    )
    language = repository_language(root)
    if builtin:
        devcore_readiness(provider, context, identity)
    else:
        connection = existing_database()
        if connection is not None:
            with closing(connection) as db:
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='forge_executions_v1'"
                ).fetchone():
                    store = SQLiteExecutionStore(db)
                    for capability, operation in (
                        ("hosted-release", "publish"),
                        ("product-certification", "certify"),
                    ):
                        key = ExecutionKey(
                            capability,
                            identity["owner"]["id"],
                            identity["id"],
                            context.version,
                            operation,
                        )
                        attempts = store.related(key)
                        if attempts and not (
                            operation == "publish"
                            and publication_retry is not None
                            and attempts[-1][1:] == publication_retry
                            and previous == revision
                        ):
                            raise ValueError(
                                "Existing release reservation. Resume the original release before integration."
                            )
    if plan["downstream"]:
        targets = release_targets(
            root / plan["downstream"]["registry"], context.repository.split("/")[0]
        )
        if not targets:
            raise ValueError("No enrolled downstream synchronization targets")
        plan["downstream_targets"] = targets
        if builtin:
            plan["consumer_revisions"] = verify_pins(
                context.repository.split("/")[0], targets, context.version, request
            )
    plan["hosted"] = hosted_plan(provider, context, identity, workflows, previous)
    if builtin:
        plan["actor"] = plan["hosted"]["operator"]
    result = dict(
        plan,
        state="verified"
        if builtin or (certification_ready and publication_available)
        else "planning-only",
        execution_supported=builtin or (certification_ready and publication_available),
        steps=release_steps(context, publication_available, certification_ready),
        publication_supported=publication_available,
        certification_ready=certification_ready,
        default_branch=identity["default_branch"],
        repository_id=identity["id"],
        owner_id=identity["owner"]["id"],
        language=language,
        local_adapters=sorted(adapters(language)),
        workflows=workflows,
        ahead=comparison.get("ahead_by"),
    )
    if "consumer_qualification" in plan:
        from forge_release.downstream import impact

        result.update(impact(provider, result))
    return result


def revalidate(
    provider: GitHub, context: ReleaseContext, approved: Record, *, integrated: bool = False
) -> None:
    """Permit only the exact approved target transition after integration."""
    if not approved["execution_supported"]:
        raise ValueError("Independent execution is unavailable")
    current = preflight(provider, context.policy, context.source, context.revision, context=context)
    expected = dict(approved, target_revision=context.revision, ahead=0) if integrated else approved
    if current != expected:
        raise ValueError("Release inputs changed after approval. Review a new plan.")
    if request(f"{provider.base}/git/matching-refs/tags/{expected['tag']}"):
        raise ValueError("Release tag conflict after approval")
    context.recheck(Path.cwd(), include_quality=True)
    if (
        checkout(Path.cwd()) != context.revision
        or provider.branch_revision(context.source) != context.revision
        or provider.branch_revision(expected["target"]) != expected["target_revision"]
    ):
        raise ValueError("Source or target moved after release approval")


def verify_dispatch_access(provider: GitHub, context: ReleaseContext, plan: Record) -> None:
    """Recheck hosted authority for a new certification after publication has completed."""
    identity = provider.identity()
    if (
        identity["id"] != plan["repository_id"]
        or identity["owner"]["id"] != plan["owner_id"]
        or identity["permissions"].get("push") is not True
        or identity.get("archived")
        or identity.get("disabled")
        or identity["default_branch"] != plan["default_branch"]
    ):
        raise ValueError("Certification repository access changed")
    default = identity["default_branch"]
    workflows = workflow_plan(provider, context, default, provider.branch_revision(default))
    for name, receipt in workflows.items():
        approved = plan["workflows"][name]
        if any(receipt.get(key) != value for key, value in approved.items()):
            raise ValueError("Certification workflow changed after publication")
    current = hosted_plan(provider, context, identity, workflows, context.revision)
    if "hosted" in plan and current != plan["hosted"]:
        raise ValueError("Hosted prerequisites changed after publication")
