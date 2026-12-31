"""Publication-only adapter for already integrated, independently owned products."""

import argparse
import subprocess
import time
import zipfile
import zlib
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from forge_core.ecosystem import Record
from forge_core.persistence import ExecutionKey, ExecutionTenant
from forge_core.recovery import RecoveryState, reconcile
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import submit
from forge_release.cli import version_tuple
from forge_release.discovery import BUILTIN, ReleaseContext, resolve
from forge_release.evidence import (
    database,
    fingerprint,
    latest,
    record,
    require_historical_local,
    require_local,
)
from forge_release.materialization import install, staging
from forge_release.operations import approval, authorization, gate, monitor, workflow_schema
from forge_release.preflight import preflight
from forge_release.provider import GitHub, request
from forge_release.qualification import qualification_plan
from forge_release.release_assets import positive, verify_assets
from forge_release.release_status import ReleaseStatus
from forge_release.workflow_identity import candidate_runs, correlated_runs, verify_run


def publication_scope(repository: str, version: str) -> str:
    """Address evidence without depending on a local checkout."""
    version_tuple(version)
    return f"{repository}@{version}"


def publication_key(plan: Record) -> ExecutionKey:
    """One lifetime reservation per tenant and version, regardless of candidate policy."""
    return ExecutionKey(
        "hosted-release", plan["owner_id"], plan["repository_id"], plan["version"], "publish"
    )


def outcome(receipt: Record, phase: str, **details: object) -> Record:
    """Append lifecycle observations, never deriving certification success from publication."""
    plan = receipt["plan"]
    state = {
        "publication-verified": "verified",
        "publication-failed": "failed",
        "verification-failed": "failed",
    }.get(phase, "pending")
    result = dict(receipt, publication=phase, state=state, certification="pending", **details)
    if "downstream_evidence" in receipt:
        result["consumers"] = receipt["downstream_evidence"]["consumers"]
    if state != "verified":
        result["recovery"] = (
            "Inspect the original run and use observe-publication. Do not republish."
        )
    record("product-publication", publication_scope(plan["repository"], plan["version"]), result)
    return result


def observe_run(
    provider: GitHub,
    plan: Record,
    number: int,
    correlation: str,
    role: str = "publication",
) -> Record:
    """Allow bounded title propagation without accepting incomplete run identity."""
    expected = f"Forge {role} / " + correlation
    for attempt in range(4):
        row = provider.run(number)
        title = row.get("display_title")
        if title and title == row.get("name") and title != expected:
            # Validate every other identity field before allowing another read.
            verify_run(plan, dict(row, display_title=expected), number, correlation, role)
            if attempt < 3:
                time.sleep(2**attempt)
                continue
        verify_run(plan, row, number, correlation, role)
        return row
    raise ValueError("Run observation exhausted")


def verify_retry_eligibility(provider: GitHub, receipt: Record, number: int) -> None:
    """Fail closed unless the original attempt stopped before publication."""
    plan = receipt["plan"]
    row = provider.run(number)
    verify_run(plan, row, number, receipt["request"])
    if row["status"] != "completed" or row["conclusion"] != "failure":
        raise ValueError("Retry requires a terminal failed publication run")
    workflow = plan["publication"]["workflow"]
    definition = provider.definition(row["path"], plan["revision"])
    if definition["definition_sha"] != plan["workflows"][workflow]["definition_sha"]:
        raise ValueError("Retry workflow differs from approval")
    jobs = provider.jobs(number)
    if (
        len(jobs) != 2
        or {job["name"] for job in jobs} != {"build", "publish"}
        or any(job["status"] != "completed" or job["run_id"] != number for job in jobs)
    ):
        raise ValueError("Ambiguous publication job inventory")
    build = next(job for job in jobs if job["name"] == "build")
    publish = next(job for job in jobs if job["name"] == "publish")
    steps = build["steps"]
    if not isinstance(steps, list):
        raise ValueError("Missing authorization step evidence")
    authorization = [step for step in steps if step["name"] == "Authorize publication"]
    if (
        build["conclusion"] != "failure"
        or publish["conclusion"] != "skipped"
        or len(authorization) != 1
        or authorization[0]["conclusion"] != "failure"
        or any(step["status"] != "completed" for step in steps)
        or any(
            step["conclusion"] != "skipped"
            for step in steps
            if step["name"] not in {"Set up job", "Authorize publication", "Complete job"}
        )
    ):
        raise ValueError("Retry requires failure before build or publication")
    if provider.artifacts(number):
        raise ValueError("Retry refused: original run produced artifacts")
    if request(f"{provider.base}/git/matching-refs/tags/{plan['tag']}") or any(
        release["tag_name"] == plan["tag"] for release in provider.releases()
    ):
        raise ValueError("Retry refused: publication tag or release already exists")
    final = provider.run(number)
    verify_run(plan, final, number, receipt["request"])
    if final["status"] != "completed" or final["conclusion"] != "failure":
        raise ValueError("Original publication run changed during retry verification")


def observe_product(
    provider: GitHub,
    version: str,
    timeout: int,
    plain: bool,
    *,
    display: ReleaseStatus | None = None,
    destination: Path | None = None,
) -> Record:
    """Reconcile only an existing approval and reservation. Never dispatch here."""
    scope = publication_scope(provider.repository, version)
    receipt = latest("product-approval", scope)
    if not receipt:
        raise ValueError("No local publication approval. Inspect the original execution store.")
    receipt.pop("observed", None)
    plan = receipt["plan"]
    identity = provider.identity()
    if (
        plan["repository"] != provider.repository
        or plan["version"] != version
        or plan["repository_id"] != identity["id"]
        or plan["owner_id"] != identity["owner"]["id"]
        or receipt["approval"] != authorization("publish-only", provider.repository, plan)
    ):
        raise ValueError("Publication approval identity mismatch")
    correlation = receipt["request"]
    key = publication_key(plan)
    workflow = plan["publication"]["workflow"]

    def find(token: str) -> list[int]:
        return correlated_runs(provider, plan, "publication", token)

    with closing(database()) as db:
        store = SQLiteExecutionStore(db)
        attempts = store.related(key)
        if not attempts or attempts[-1][1] != correlation:
            raise ValueError("Conflicting or missing publication reservation")
        result = reconcile(
            store,
            ExecutionTenant(key.capability, key.installation_id, key.repository_id),
            correlation,
            find,
        )
    if result.state != RecoveryState.CONFIRMED or result.run_id is None:
        return outcome(receipt, "publication-unresolved", resolution=result.state.value)
    number = result.run_id
    receipt["run_id"] = number

    def observation() -> Record:
        try:
            return observe_run(provider, plan, number, correlation)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            outcome(receipt, "publication-unresolved", error=str(exc))
            raise

    row = observation()
    if row["status"] != "completed":
        outcome(receipt, "publication-running")
        monitor(
            provider,
            provider.repository,
            [number],
            plan["revision"],
            timeout,
            plain,
            display=display,
        )
        row = observation()
    if row["status"] != "completed":
        return outcome(receipt, "publication-running")
    if row["conclusion"] != "success":
        return outcome(receipt, "publication-failed", conclusion=row["conclusion"])
    outcome(receipt, "release-unverified")
    try:
        definition = provider.definition(row["path"], plan["revision"])
        if definition["definition_sha"] != plan["workflows"][workflow]["definition_sha"]:
            raise ValueError("Publication workflow differs from approval")
        with staging(destination) as stage:
            verified = verify_assets(provider, plan, number, correlation, stage=stage)
            if "consumer_qualification" in plan:
                qualified = receipt["downstream_evidence"]["assets"]
                actual = [
                    {k: v for k, v in row.items() if k != "asset_id"} for row in verified["assets"]
                ]
                if actual != qualified:
                    raise ValueError("Published artifacts differ from downstream qualification")
            previous = latest("product-verified", scope)
            previous.pop("observed", None)
            if previous and previous != verified:
                raise ValueError("Previously verified release or asset identity changed")
            final = observe_run(provider, plan, number, correlation)
            if final["status"] != "completed" or final["conclusion"] != "success":
                raise ValueError("Publication run changed during verification")
            if stage is not None and destination is not None:
                install(stage, destination, verified)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        zipfile.BadZipFile,
        zlib.error,
        RecursionError,
        subprocess.SubprocessError,
    ) as exc:
        return outcome(receipt, "verification-failed", error=str(exc))
    if not previous:
        record("product-verified", scope, verified)
    if destination is not None:
        receipt["materialization"] = {
            "schema_version": 1,
            "destination": str(destination.absolute()),
            "repository": provider.repository,
            "version": version,
            "revision": plan["revision"],
            "run_id": number,
            "request_id": correlation,
            "verification_sha256": fingerprint(verified),
        }
    return outcome(receipt, "publication-verified", **verified)


def publication_plan(
    provider: GitHub,
    context: ReleaseContext,
    *,
    publication_retry: tuple[str, int] | None = None,
    historical_engine: str | None = None,
) -> Record:
    """Require the exact already-integrated candidate and every authenticated gate."""
    if context.contract_source == BUILTIN:
        raise ValueError("Use release for the DevCore distribution")
    plan = preflight(
        provider,
        context.policy,
        context.source,
        context.revision,
        context=context,
        publication_retry=publication_retry,
    )
    if plan["target_revision"] != context.revision:
        raise ValueError("Publication requires an already integrated candidate")
    if plan["downstream"]:
        raise ValueError("Independent synchronization is unavailable")
    workflow = plan["publication"]["workflow"]
    if not plan["workflows"][workflow]["correlated"]:
        raise ValueError(
            "Publication requires a Forge publication run-name with the mapped request ID"
        )
    if not plan["publication_supported"]:
        raise ValueError("Reserve SHA256SUMS and forge-provenance.json for publication metadata")
    evidence = qualification_plan(
        provider,
        context.policy,
        context.repository,
        context.source,
        context.revision,
        context=context,
        historical_engine=historical_engine,
        approved=plan,
    )
    if evidence["local"] != "verified" or any(
        stage["state"] != "verified" for stage in evidence["hosted"]
    ):
        raise ValueError(
            f"Complete all local and hosted qualification before publication: {evidence}"
        )
    return dict(
        plan, operation="publish-only", qualification_runs=[s["run_id"] for s in evidence["hosted"]]
    )


def retry_binding(prior: Record, current: Record) -> Record:
    """Permit only explicitly qualified engine transitions; retain every other binding."""
    previous = prior["engine_version"]
    engine = current["engine_version"]
    if previous != engine and (previous, engine) != ("0.12.11", "0.12.12"):
        raise ValueError(
            f"Unsupported publication recovery engine transition: {previous} -> {engine}"
        )
    return dict(current, engine_version=previous)


def publish_product(
    args: argparse.Namespace, *, release: Record | None = None, display: ReleaseStatus | None = None
) -> Record:
    """Dispatch only the approved repository workflow, never integrate or certify."""
    if (
        args.action != ("publish-only" if release is None else "release")
        or not 1 <= args.timeout <= 86400
    ):
        raise ValueError("Use publish-only with a timeout in 1–86400 seconds")
    context = resolve(Path.cwd(), args.profile, args.repository)
    if (
        args.version
        and args.version != context.version
        or args.branch
        and args.branch != context.source
        or args.revision
        and args.revision != context.revision
    ):
        raise ValueError("Requested candidate differs from checkout")
    if context.contract_source == BUILTIN:
        raise ValueError("Use release for the DevCore distribution")
    args.repository = context.repository
    provider = GitHub(context.repository)
    scope = publication_scope(context.repository, context.version)
    existing = latest("product-approval", scope)
    retry = getattr(args, "retry_run", None)
    if retry is not None and not existing:
        raise ValueError("Retry requires an existing publication approval")
    if existing:
        prior = existing["plan"]
        current = context.describe()
        if retry is not None:
            current = retry_binding(prior, current)
        changed = [k for k, v in current.items() if prior.get(k) != v]
        if changed:
            raise ValueError(
                f"Changed publication candidate: {', '.join(changed)}. Inspect with observe-publication."
            )
        if retry is None:
            return observe_product(
                provider, context.version, args.timeout, args.json, display=display
            )
        if release is not None:
            raise ValueError("Use publish-only for publication recovery")
        verify_retry_eligibility(provider, existing, retry)
    predecessor = (existing["request"], retry) if retry is not None else None
    historical_engine = None
    if (
        retry is not None
        and existing["plan"]["engine_version"] != context.describe()["engine_version"]
    ):
        historical_engine = existing["plan"]["engine_version"]
    plan = publication_plan(
        provider, context, publication_retry=predecessor, historical_engine=historical_engine
    )
    if retry is not None:
        prior = existing["plan"]
        if existing["approval"] != authorization("publish-only", context.repository, prior):
            raise ValueError("Original publication approval identity mismatch")
        if retry_binding(prior, plan) != prior:
            raise ValueError("Retry publication plan differs from original approval")
    retry_token = None
    if release is not None:
        approval(args, dict(release, operation="release", publish=True))
        expected = dict(
            release,
            target_revision=context.revision,
            ahead=0,
            operation="publish-only",
            qualification_runs=plan["qualification_runs"],
        )
        if plan != expected:
            raise ValueError("Publication differs from approved integration")
        token = authorization("publish-only", context.repository, plan)
    else:
        token = approval(
            args,
            plan
            if retry is None
            else dict(
                plan,
                retry_run=retry,
                prior_request=existing["request"],
                prior_approval=existing["approval"],
            ),
        )
        if retry is not None:
            retry_token = token
            token = authorization("publish-only", context.repository, plan)
    if (
        publication_plan(
            provider, context, publication_retry=predecessor, historical_engine=historical_engine
        )
        != plan
    ):
        raise ValueError("Publication inputs changed after approval")
    downstream = {}
    if "consumer_qualification" in plan:
        from forge_release.downstream import check_consumers

        downstream = check_consumers(provider, plan)
        if downstream.get("state") == "failed":
            return downstream
        if (
            publication_plan(
                provider,
                context,
                publication_retry=predecessor,
                historical_engine=historical_engine,
            )
            != plan
        ):
            raise ValueError("Downstream inputs changed during qualification")
    key = publication_key(plan)
    spec = plan["publication"]
    workflow = spec["workflow"]

    def send(correlation: str) -> int:
        receipt: Record = {"plan": plan, "approval": token, "request": correlation}
        if retry is not None:
            receipt["retry_run"] = retry
            receipt["retry_approval"] = retry_token
            receipt["prior_request"] = existing["request"]
            receipt["prior_approval"] = existing["approval"]
            receipt["prior_engine_version"] = existing["plan"]["engine_version"]
            receipt["recovery_engine_version"] = plan["engine_version"]
            if "release_approval" in existing:
                receipt["release_approval"] = existing["release_approval"]
        if release is not None:
            receipt["release_approval"] = args.approve
        if downstream:
            receipt["downstream_evidence"] = downstream
        record("product-approval", scope, receipt)
        outcome(receipt, "publication-reserved")
        if historical_engine is None:
            require_local(context.repository, context.revision)
        else:
            require_historical_local(context.repository, context.revision, historical_engine)
        for gate_name, number in zip(
            plan["qualification"], plan["qualification_runs"], strict=True
        ):
            gate(provider, number, context.repository, context.revision, context.source, gate_name)
        workflow_schema(provider, workflow, context.revision, approved=plan["workflows"][workflow])
        if request(f"{provider.base}/git/matching-refs/tags/{plan['tag']}") or any(
            r["tag_name"] == plan["tag"] for r in provider.releases()
        ):
            raise ValueError("Publication conflict before dispatch")
        context.recheck(Path.cwd(), include_quality=True)
        if (
            provider.branch_revision(context.source) != context.revision
            or provider.branch_revision(plan["target"]) != context.revision
        ):
            raise ValueError("Publication branch moved")
        if retry is not None:
            verify_retry_eligibility(provider, existing, retry)
        elif candidate_runs(provider, plan, "publication"):
            raise ValueError("Existing hosted publication requires reconciliation")
        logical: Record = {
            "revision": context.revision,
            "version": context.version,
            "request_id": correlation,
            "publish": True,
            "hosted_candidate": True,
        }
        if downstream:
            from forge_release.downstream import dispatch_inputs

            logical.update(dispatch_inputs(provider, plan))
        inputs = {name: logical[role] for role, name in spec["inputs"].items()}
        submitted = positive(provider.dispatch(workflow, plan["target"], inputs))
        outcome(receipt, "publication-submitted", run_id=submitted)
        return submitted

    with closing(database()) as db:
        store = SQLiteExecutionStore(db)
        attempts = store.related(key)
        if retry is None:
            if attempts:
                raise ValueError("Existing version reservation. Inspect with observe-publication.")
        else:
            if not attempts or attempts[-1][1:] != (existing["request"], retry):
                raise ValueError("Retry requires the latest confirmed publication reservation")
            key = replace(key, base_sha=str(retry))
            verify_retry_eligibility(provider, existing, retry)
        result = submit(store, key, send, lambda _: [])
    receipt = latest("product-approval", scope)
    if not receipt or receipt["approval"] != token or receipt["request"] != result.correlation:
        raise ValueError("Unresolved prior reservation. Inspect publication history.")
    return observe_product(provider, context.version, args.timeout, args.json, display=display)
