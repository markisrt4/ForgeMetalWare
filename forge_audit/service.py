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
) -> SubmissionResult:
    """Authorize the request and reconcile or submit its immutable revision."""
    authorize(request, grant, profiles)
    key = ExecutionKey(
        capability="audit",
        installation_id=request.installation_id,
        repository_id=request.repository_id,
        sha=request.sha,
        scope=request.scope,
        base_sha=request.base_sha or "",
    )
    return submit(
        store,
        key,
        lambda correlation: dispatch(request, correlation),
        lambda correlation: find_runs(request, correlation),
    )
