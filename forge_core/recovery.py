"""Recover external execution receipts without resubmitting ambiguous requests."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from forge_core.persistence import ExecutionStore, ExecutionTenant


class RecoveryState(Enum):
    """Outcome of reconciling a durable execution reservation."""

    CONFIRMED = "confirmed"
    UNRESOLVED = "unresolved"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class RecoveryResult:
    """Reconciliation outcome without exposing external response contents."""

    state: RecoveryState
    run_id: int | None = None


def reconcile(
    store: ExecutionStore,
    tenant: ExecutionTenant,
    correlation: str,
    find_runs: Callable[[str], list[int]],
) -> RecoveryResult:
    """Persist exactly one matching receipt; never initiate another dispatch."""
    existing = store.receipt(tenant, correlation)
    if existing is not None:
        return RecoveryResult(RecoveryState.CONFIRMED, existing)
    matches = find_runs(correlation)
    if not matches:
        return RecoveryResult(RecoveryState.UNRESOLVED)
    if len(matches) != 1 or type(matches[0]) is not int or matches[0] <= 0:
        return RecoveryResult(RecoveryState.CONFLICT)
    run_id = matches[0]
    try:
        store.record_run(tenant, correlation, run_id)
    except ValueError:
        return RecoveryResult(RecoveryState.CONFLICT)
    return RecoveryResult(RecoveryState.CONFIRMED, run_id)
