"""Authorize audit execution before reserving or submitting workflows."""

from collections.abc import Callable
from pathlib import Path

from forge_audit.authorization import AuditGrant, AuditRequest, authorize
from forge_core.persistence import ExecutionKey, ExecutionStore
from forge_core.submission import SubmissionResult, submit


def submit_audit(
    store: ExecutionStore,
    request: AuditRequest,
    grant: AuditGrant,
    profiles: Path,
    dispatch: Callable[[AuditRequest, str], int],
    find_runs: Callable[[AuditRequest, str], list[int]],
    *,
    occurrence: int | None = None,
) -> SubmissionResult:
    """Authorize the request and reconcile or submit its immutable revision."""
    authorize(request, grant, profiles)
    if occurrence is not None and (
        type(occurrence) is not int or occurrence <= 0 or request.scope == "changed"
    ):
        raise ValueError("Expected a positive UTC schedule slot")
    key = ExecutionKey(
        capability="audit",
        installation_id=request.installation_id,
        repository_id=request.repository_id,
        sha=request.sha,
        scope=request.scope if occurrence is None else f"{request.scope}@{occurrence}",
        base_sha=request.base_sha or "",
    )
    return submit(
        store,
        key,
        lambda correlation: dispatch(request, correlation),
        lambda correlation: find_runs(request, correlation),
    )
