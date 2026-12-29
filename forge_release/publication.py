"""Submit and observe the approved hosted release without local wheel rebuilding."""

import re
from contextlib import closing

from forge_core.ecosystem import Record
from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import SubmissionState, submit
from forge_release.evidence import database, record, require_local
from forge_release.operations import monitor, workflow_schema
from forge_release.provider import GitHub, request
from forge_release.release_status import ReleaseStatus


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
        if (
            run.get("id") != number
            or run.get("repository", {}).get("id") != key.repository_id
            or run.get("head_repository", {}).get("id") != key.repository_id
            or run.get("path") != ".github/workflows/package-release.yml"
            or run.get("head_branch") != "main"
            or run.get("event") != "workflow_dispatch"
            or run.get("display_title") != f"Forge release / {correlation}"
            or not re.fullmatch(r"[a-f0-9]{40}", str(run.get("head_sha")))
            or (old.base_sha and old.base_sha != run.get("head_sha"))
        ):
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
            raise ValueError(
                "Earlier publication may have changed release assets; inspect recovery"
            )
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
        return [
            row["id"]
            for row in provider.runs("main", revision, "package-release.yml")
            if row.get("display_title") == f"Forge release / {correlation}"
            and row.get("head_repository", {}).get("id") == remote["id"]
            and row.get("event") == "workflow_dispatch"
        ]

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
    record("publication", repo, report)
    if result.state is not SubmissionState.CONFIRMED or result.run_id is None:
        return report
    return finish_publication(provider, report, timeout, plain, display)


def observe_publication(
    provider: GitHub, revision: str, version: str, timeout: int, plain: bool
) -> Record:
    """Reattach after tag creation without ever entering a dispatch path."""
    if provider.revision("tags/v" + version) != revision:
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
                return [
                    run["id"]
                    for run in provider.runs("main", revision, "package-release.yml")
                    if run.get("display_title") == f"Forge release / {token}"
                    and run.get("head_repository", {}).get("id") == remote["id"]
                    and run.get("event") == "workflow_dispatch"
                ]

            tenant = ExecutionTenant(key.capability, key.installation_id, key.repository_id)
            number = reconcile(store, tenant, correlation, find).run_id
            if number is None:
                raise ValueError("Publication unresolved. Inspect request " + correlation)
        publication_key(store, provider, key)
    report = {"revision": revision, "version": version, "run_id": number, "request": correlation}
    return finish_publication(provider, report, timeout, plain, None)


def finish_publication(
    provider: GitHub, report: Record, timeout: int, plain: bool, display: ReleaseStatus | None
) -> Record:
    """Require both synchronization and certification before reporting success."""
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
        jobs = provider.jobs(number)
        for name in ("publish", "certify"):
            passed = any(j["name"] == name and j["conclusion"] == "success" for j in jobs)
            report[name] = "verified" if passed else "unverified"
            if observed["state"] == "verified" and not passed:
                raise ValueError(f"Release workflow did not complete {name}")
        if report["publish"] == "verified" and report["certify"] != "verified":
            observed["recovery"] = (
                f"Preserve published assets. Use resume-certification --version {report['version']} "
                f"--run {number} with the original profile."
            )
    result = dict(report, **observed)
    record("publication", provider.repository, result)
    return result
