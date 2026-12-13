"""Coordinate durable reservations and external workflow submission."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from forge_core.persistence import ExecutionKey, ExecutionStore, ExecutionTenant
from forge_core.recovery import RecoveryState, reconcile


class SubmissionState(Enum):
    """Describe the known outcome of a submission attempt."""

    CONFIRMED = "confirmed"
    PENDING = "pending"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class SubmissionResult:
    """Return a durable correlation and any confirmed external receipt."""

    correlation: str
    state: SubmissionState
    run_id: int | None = None


def submit(
    store: ExecutionStore,
    key: ExecutionKey,
    dispatch: Callable[[str], int],
    find_runs: Callable[[str], list[int]],
) -> SubmissionResult:
    """Submit only a new reservation; reconcile all existing reservations."""
    tenant = ExecutionTenant(key.capability, key.installation_id, key.repository_id)
    correlation, created = store.reserve(key)
    if not created:
        result = reconcile(store, tenant, correlation, find_runs)
        state = {
            RecoveryState.CONFIRMED: SubmissionState.CONFIRMED,
            RecoveryState.UNRESOLVED: SubmissionState.PENDING,
            RecoveryState.CONFLICT: SubmissionState.CONFLICT,
        }[result.state]
        return SubmissionResult(correlation, state, result.run_id)
    try:
        run_id = dispatch(correlation)
    except (OSError, ValueError, KeyError, TypeError):
        return SubmissionResult(correlation, SubmissionState.PENDING)
    if type(run_id) is not int or run_id <= 0:
        return SubmissionResult(correlation, SubmissionState.PENDING)
    try:
        store.record_run(tenant, correlation, run_id)
    except ValueError:
        return SubmissionResult(correlation, SubmissionState.CONFLICT)
    return SubmissionResult(correlation, SubmissionState.CONFIRMED, run_id)
