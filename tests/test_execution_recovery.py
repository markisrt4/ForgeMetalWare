"""Verify shared recovery without duplicate external submission."""

import sqlite3
from pathlib import Path

from forge_core.persistence import ExecutionKey, ExecutionTenant
from forge_core.recovery import RecoveryState, reconcile
from forge_core.sqlite_store import SQLiteExecutionStore


def test_restart_recovery(tmp_path: Path) -> None:
    """Reconcile a pending reservation after reopening the database."""
    path = tmp_path / "state.sqlite3"
    tenant = ExecutionTenant("audit", 1, 2)
    key = ExecutionKey("audit", 1, 2, "a" * 40, "full")
    db = sqlite3.connect(path)
    try:
        correlation, _ = SQLiteExecutionStore(db).reserve(key)
    finally:
        db.close()
    db = sqlite3.connect(path)
    try:
        store = SQLiteExecutionStore(db)
        assert store.reserve(key) == (correlation, False)
        assert reconcile(store, tenant, correlation, lambda _: []).state == (
            RecoveryState.UNRESOLVED
        )
        assert reconcile(store, tenant, correlation, lambda _: [1, 2]).state == (
            RecoveryState.CONFLICT
        )
        assert store.receipt(tenant, correlation) is None
        result = reconcile(store, tenant, correlation, lambda _: [42])
        assert result.state == RecoveryState.CONFIRMED
        assert result.run_id == 42

        def unexpected_lookup(_: str) -> list[int]:
            """Fail if a confirmed receipt causes another external lookup."""
            raise AssertionError("Unexpected external lookup")

        assert reconcile(store, tenant, correlation, unexpected_lookup) == result
    finally:
        db.close()
