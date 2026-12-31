"""Reconcile certification evidence without creating or retrying hosted work."""

from collections.abc import Callable

from forge_core.ecosystem import Record
from forge_release.artifact_metadata import positive
from forge_release.provider import Provider


def successful_job(jobs: list[Record], name: str, number: int) -> bool:
    """Require one completed job for the exact run, never a similarly named job."""
    matches = [job for job in jobs if job.get("name") == name]
    return (
        len(matches) == 1
        and type(matches[0].get("run_id")) is int
        and matches[0]["run_id"] == number
        and matches[0].get("status") == "completed"
        and matches[0].get("conclusion") == "success"
    )


def reconcile_certification(
    provider: Provider,
    number: int,
    required: tuple[str, ...],
    observe: Callable[[], Record],
    verify: Callable[[], None],
) -> Record:
    """Bracket job and publication checks with adapter-authenticated observations."""
    positive(number)
    if not required or len(set(required)) != len(required):
        raise ValueError("Ambiguous certification policy")
    first = observe()
    if first["status"] != "completed":
        return {"state": "pending", "jobs": {}}
    jobs = provider.jobs(number)
    passed = {name: successful_job(jobs, name, number) for name in required}
    state = "failed"
    if first["conclusion"] == "success" and all(passed.values()):
        verify()
        state = "verified"
    final = observe()
    fields = ("id", "head_sha", "workflow_id", "run_attempt", "status", "conclusion")
    if any(first.get(field) != final.get(field) for field in fields):
        raise ValueError("Certification run changed during verification")
    return {"state": state, "jobs": passed}
