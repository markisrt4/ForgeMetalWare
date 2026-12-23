"""Submit and observe the approved hosted release without local wheel rebuilding."""

from contextlib import closing

from forge_core.ecosystem import Record
from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import SubmissionState, submit
from forge_release.evidence import database, record, require_local
from forge_release.operations import monitor, workflow_schema
from forge_release.provider import GitHub
from forge_release.release_status import ReleaseStatus


def publish_hosted(
    provider: GitHub,
    revision: str,
    version: str,
    timeout: int,
    plain: bool,
    *,
    display: ReleaseStatus | None = None,
) -> Record:
    """Reserve one publication per version and reconcile uncertain dispatches."""
    repo = provider.repository
    require_local(repo, revision)
    if provider.revision("main") != revision:
        raise ValueError("Main differs from the approved release revision")
    schema = workflow_schema(provider, "package-release.yml", revision)
    if "hosted_candidate" not in schema["inputs"]:
        raise ValueError("Hosted release packaging is not supported")
    remote = provider.identity()
    key = ExecutionKey("hosted-release", remote["owner"]["id"], remote["id"], version, "publish")

    def send(correlation: str) -> int:
        if provider.revision("main") != revision:
            raise ValueError("Main moved before publication")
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

    with closing(database()) as db:
        result = submit(SQLiteExecutionStore(db), key, send, find)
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
    observed = monitor(provider, repo, [result.run_id], revision, timeout, plain, display=display)
    if observed["state"] == "verified":
        jobs = provider.jobs(result.run_id)
        for name in ("publish", "certify"):
            if not any(j["name"] == name and j["conclusion"] == "success" for j in jobs):
                raise ValueError(f"Release workflow did not complete {name}")
    return dict(report, **observed)
