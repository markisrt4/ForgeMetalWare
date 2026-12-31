"""Submit and observe the approved hosted release without local wheel rebuilding."""

import re
from contextlib import closing

from forge_core.ecosystem import Record
from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import SubmissionState, submit
from forge_release.certification_service import reconcile_certification
from forge_release.discovery import ReleaseContext
from forge_release.evidence import database, existing_database, record, require_local
from forge_release.operations import monitor, workflow_schema
from forge_release.provider import GitHub, request
from forge_release.release_status import ReleaseStatus
from forge_release.session_progress import stage as progress_stage
from forge_release.workflow_identity import recovery_runs, require_run


def package_runs(provider: GitHub, key: ExecutionKey, token: str) -> list[int]:
    """Reconcile only exact DevCore dispatches, including legacy revisionless keys."""
    title = f"Forge release / {token}"
    matches = []
    for row in recovery_runs(provider, "main", key.base_sha, "package-release.yml"):
        if row.get("display_title") == title:
            require_run(
                row,
                row["id"],
                "package-release.yml",
                "main",
                repository_id=key.repository_id,
                revision=key.base_sha,
                title=title,
            )
            matches.append(row["id"])
    return matches


def failed_before_publication(jobs: list[Record]) -> bool:
    """Recognize known failures before any publication mutation."""
    expected = {"package / candidate": "success", "publish": "failure", "certify": "skipped"}
    if (
        len(jobs) != len(expected)
        or any(
            job.get("status") != "completed"
            or expected.get(str(job.get("name"))) != job.get("conclusion")
            for job in jobs
        )
        or {job.get("name") for job in jobs} != set(expected)
    ):
        return False
    publish = next(job for job in jobs if job["name"] == "publish")
    steps = publish.get("steps", [])
    failures = {
        "Require the closed package and revision before reading checksums",
        "Check distribution credentials",
    }
    failed = [
        step
        for step in steps
        if step.get("name") in failures and step.get("conclusion") == "failure"
    ]
    if len(failed) != 1 or failed[0].get("status") != "completed":
        return False
    required = {
        "Publish verified release": "skipped",
        "Publish public distribution": "skipped",
        "Synchronize registered version pins": "skipped",
    }
    for name, conclusion in required.items():
        matches = [step for step in steps if step.get("name") == name]
        if len(matches) != 1 or (
            matches[0].get("status") != "completed" or matches[0].get("conclusion") != conclusion
        ):
            return False
    return True


def require_unpublished(provider: GitHub, version: str) -> None:
    """Require readable, conflict-free private and configured public inventories."""
    identity = provider.identity()
    settings = provider.action_settings("variables", identity["owner"]["type"])
    distribution = GitHub(settings["FORGE_CI_DIST_REPOSITORY"])
    for target in (provider, distribution):
        if target.identity()["full_name"] != target.repository:
            raise ValueError("Publication recovery repository identity mismatch")
        refs = request(f"{target.base}/git/matching-refs/tags/v{version}")
        if (
            not isinstance(refs, list)
            or refs
            or any(row["tag_name"] == f"v{version}" for row in target.releases())
        ):
            raise ValueError(
                "Earlier publication may have changed release assets; inspect recovery"
            )


def publication_key(
    store: SQLiteExecutionStore, provider: GitHub, key: ExecutionKey
) -> ExecutionKey:
    """Allow a new revision only after all older attempts are proven pre-publication failures."""
    previous = store.related(key)
    reusable: list[ExecutionKey] = []
    for old, correlation, number in previous:
        if number is None:
            if old.base_sha in {"", key.base_sha}:
                # Reconcile this pending reservation, never submit another.
                reusable.append(old)
                continue
            raise ValueError("Earlier publication is unresolved; inspect its original request")
        run = provider.run(number)
        try:
            require_run(
                run,
                number,
                "package-release.yml",
                "main",
                repository_id=key.repository_id,
                revision=old.base_sha or None,
                title=f"Forge release / {correlation}",
            )
        except ValueError as exc:
            raise ValueError("Earlier publication receipt identity mismatch") from exc
        if not re.fullmatch(r"[a-f0-9]{40}", str(run.get("head_sha"))):
            raise ValueError("Earlier publication receipt identity mismatch")
        if run.get("head_sha") == key.base_sha:
            reusable.append(old)
            continue
        if run.get("status") != "completed" or run.get("conclusion") != "failure":
            raise ValueError("Earlier publication is not a confirmed failed attempt")
        jobs = provider.jobs(number)
        expected = {
            "package / candidate": "failure",
            "publish": "skipped",
            "certify": "skipped",
        }
        if (
            len(jobs) != len(expected)
            or any(
                job.get("status") != "completed"
                or expected.get(str(job.get("name"))) != job.get("conclusion")
                for job in jobs
            )
            or {job.get("name") for job in jobs} != set(expected)
        ):
            if run.get("run_attempt") != 1 or not failed_before_publication(jobs):
                raise ValueError(
                    "Earlier publication may have changed release assets; inspect recovery"
                )
            require_unpublished(provider, key.sha)
    if len(reusable) > 1:
        raise ValueError("Multiple matching publication receipts; inspect recovery")
    return reusable[0] if reusable else key


def publish_hosted(
    provider: GitHub,
    revision: str,
    version: str,
    timeout: int,
    plain: bool,
    *,
    display: ReleaseStatus | None = None,
    approved_workflow: Record | None = None,
) -> Record:
    """Reserve an exact candidate and reconcile uncertain publication dispatches."""
    repo = provider.repository
    require_local(repo, revision)
    if provider.revision("main") != revision:
        raise ValueError("Main differs from the approved release revision")
    schema = workflow_schema(provider, "package-release.yml", revision, approved=approved_workflow)
    if "hosted_candidate" not in schema["inputs"]:
        raise ValueError("Hosted release packaging is not supported")
    remote = provider.identity()
    key = ExecutionKey(
        "hosted-release", remote["owner"]["id"], remote["id"], version, "publish", revision
    )

    def send(correlation: str) -> int:
        if provider.revision("main") != revision:
            raise ValueError("Main moved before publication")
        if request(f"{provider.base}/git/matching-refs/tags/v{version}"):
            raise ValueError("Existing or overlapping release tag; inspect publication recovery")
        return provider.dispatch(
            "package-release.yml",
            "main",
            {
                "request_id": correlation,
                "expected_sha": revision,
                "hosted_candidate": True,
                "publish": True,
            },
        )

    def find(correlation: str) -> list[int]:
        return package_runs(provider, candidate, correlation)

    candidate = key
    if request(f"{provider.base}/git/matching-refs/tags/v{version}"):
        raise ValueError("Existing or overlapping release tag; inspect publication recovery")
    with closing(database()) as db:
        store = SQLiteExecutionStore(db)
        key = publication_key(store, provider, key)
        result = submit(store, key, send, find)
    report: Record = {
        "state": result.state.value,
        "run_id": result.run_id,
        "request": result.correlation,
        "revision": revision,
        "version": version,
    }
    if approved_workflow is not None:
        report["workflow"] = approved_workflow
    record("publication", repo, report)
    if result.state is not SubmissionState.CONFIRMED or result.run_id is None:
        return report
    return finish_publication(provider, report, timeout, plain, display)


def resume_reserved(
    provider: GitHub, context: ReleaseContext, timeout: int, plain: bool
) -> Record | None:
    """Find the exact original package request, including the interval before tag creation."""
    context.require_enrollment()
    db = existing_database()
    if db is None:
        return None
    with closing(db):
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='forge_executions_v1'"
        ).fetchone():
            return None
        remote = provider.identity()
        key = ExecutionKey(
            "hosted-release",
            remote["owner"]["id"],
            remote["id"],
            context.version,
            "publish",
            context.revision,
        )
        if not any(old == key for old, _, _ in SQLiteExecutionStore(db).related(key)):
            return None
    return observe_publication(
        provider, context.revision, context.version, timeout, plain, require_tag=False
    )


def observe_publication(
    provider: GitHub,
    revision: str,
    version: str,
    timeout: int,
    plain: bool,
    *,
    require_tag: bool = True,
) -> Record:
    """Reattach to a unique reservation without ever entering a dispatch path."""
    if require_tag and provider.revision("tags/v" + version) != revision:
        raise ValueError("Existing release tag differs from candidate. Preserve published assets.")
    remote = provider.identity()
    key = ExecutionKey(
        "hosted-release", remote["owner"]["id"], remote["id"], version, "publish", revision
    )
    with closing(database()) as db:
        store = SQLiteExecutionStore(db)
        attempts = [(request_id, run) for old, request_id, run in store.related(key) if old == key]
        if len(attempts) != 1:
            raise ValueError(
                "Existing tag without unique local receipt. Inspect publication history."
            )
        correlation, number = attempts[0]
        if number is None:
            from forge_core.persistence import ExecutionTenant
            from forge_core.recovery import reconcile

            def find(token: str) -> list[int]:
                return package_runs(provider, key, token)

            tenant = ExecutionTenant(key.capability, key.installation_id, key.repository_id)
            receipt = reconcile(store, tenant, correlation, find)
            number = receipt.run_id
            if number is None:
                return {
                    "state": "conflict" if receipt.state.value == "conflict" else "pending",
                    "request": correlation,
                    "recovery": "Repeat release to reconcile the existing package request.",
                }
        publication_key(store, provider, key)
    report = {"revision": revision, "version": version, "run_id": number, "request": correlation}
    return finish_publication(provider, report, timeout, plain, None)


def finish_publication(
    provider: GitHub, report: Record, timeout: int, plain: bool, display: ReleaseStatus | None
) -> Record:
    """Require both synchronization and certification before reporting success."""
    progress_stage("Publication")
    number = report["run_id"]
    observed = monitor(
        provider,
        provider.repository,
        [number],
        report["revision"],
        timeout,
        plain,
        display=display,
        include_recovery=True,
    )
    if observed["state"] != "pending":
        remote = provider.identity()

        def observe() -> Record:
            row = provider.run(number)
            require_run(
                row,
                number,
                "package-release.yml",
                "main",
                repository=provider.repository,
                repository_id=remote["id"],
                owner_id=remote["owner"]["id"],
                revision=report["revision"],
                workflow_id=report.get("workflow", {}).get("id"),
                title="Forge release / " + report["request"],
            )
            return row

        def verify() -> None:
            if "workflow" in report:
                workflow_schema(
                    provider, "package-release.yml", report["revision"], approved=report["workflow"]
                )
            if provider.revision("tags/v" + report["version"]) != report["revision"]:
                raise ValueError("Published release tag changed during certification")

        checked = reconcile_certification(provider, number, ("publish", "certify"), observe, verify)
        if observed["state"] == "verified" and checked["state"] != "verified":
            raise ValueError("Release workflow did not complete publication and certification")
        for name, passed in checked["jobs"].items():
            report[name] = "verified" if passed else "unverified"
        if not checked["jobs"]:
            raise ValueError("Release workflow changed during certification")
        if report["publish"] == "verified":
            progress_stage("Publication", "PASS")
            progress_stage("Certification")
        if report["publish"] == "verified" and report["certify"] != "verified":
            jobs = provider.jobs(number)
            synchronized = any(
                step.get("name") == "Synchronize registered version pins"
                and step.get("status") == "completed"
                and step.get("conclusion") == "success"
                for job in jobs
                if job.get("name") in {"publish", "certify"}
                for step in job.get("steps", [])
            )
            if synchronized:
                observed["recovery"] = (
                    f"Preserve published assets. Use resume-certification --version "
                    f"{report['version']} --run {number} with the original profile."
                )
            else:
                observed["recovery"] = (
                    "Preserve published assets. Consumer synchronization is incomplete. "
                    "Use full rollout recovery (resume-release.yml, certification_only=false) "
                    f"for version {report['version']} and original run {number}."
                )
    result = dict(report, **observed)
    result.update(certification=report.get("certify", "pending"), certification_run=number)
    record("publication", provider.repository, result)
    return result
