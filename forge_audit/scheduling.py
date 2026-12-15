"""Submit comprehensive audits using trusted revision resolution."""

from collections.abc import Callable, Iterable
from pathlib import Path

from forge_audit.authorization import AuditGrant, AuditRequest
from forge_audit.service import submit_audit
from forge_core.persistence import ExecutionStore
from forge_core.submission import SubmissionResult


def submit_batch(
    store: ExecutionStore,
    grants: Iterable[AuditGrant],
    profiles: Path,
    resolve_head: Callable[[AuditGrant], str],
    dispatch: Callable[[AuditRequest, str], int],
    find_runs: Callable[[AuditRequest, str], list[int]],
    *,
    scope: str = "full",
    occurrence: int | None = None,
) -> list[SubmissionResult]:
    """Submit explicitly granted full or historical audits at resolved revisions."""
    if scope not in {"full", "history"}:
        raise ValueError("Unsupported comprehensive audit scope")
    results = []
    for grant in grants:
        if scope not in grant.scopes:
            continue
        request = AuditRequest(
            grant.installation_id, grant.repository_id, resolve_head(grant), scope
        )
        results.append(
            submit_audit(
                store,
                request,
                grant,
                profiles,
                dispatch,
                find_runs,
                occurrence=occurrence,
            )
        )
    return results
