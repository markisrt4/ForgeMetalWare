"""Verify shared submission orchestration under ambiguous responses."""

import sqlite3

from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import SubmissionState, submit


def test_ambiguous_submission() -> None:
    """Recover a lost response without submitting another workflow."""
    calls: list[str] = []

    def dispatch(correlation: str) -> int:
        """Simulate a lost response after the external service accepted a run."""
        calls.append(correlation)
        raise OSError("Response lost")

    with sqlite3.connect(":memory:") as db:
        store = SQLiteExecutionStore(db)
        key = ExecutionKey("audit", 1, 2, "a" * 40, "full")
        first = submit(store, key, dispatch, lambda _: [])
        assert first.state == SubmissionState.PENDING
        assert submit(store, key, dispatch, lambda _: []) == first
        result = submit(store, key, dispatch, lambda _: [42])
        assert result.state == SubmissionState.CONFIRMED
        assert result.run_id == 42
        assert result.correlation == first.correlation
        assert submit(store, key, dispatch, lambda _: []) == result
        assert calls == [first.correlation]


def test_successful_submission() -> None:
    """Persist a successful receipt and reuse it on subsequent requests."""
    with sqlite3.connect(":memory:") as db:
        store = SQLiteExecutionStore(db)
        key = ExecutionKey("audit", 1, 2, "a" * 40, "full")
        first = submit(store, key, lambda _: 123, lambda _: [])
        assert first.state == SubmissionState.CONFIRMED
        assert first.run_id == 123
        assert submit(store, key, lambda _: 456, lambda _: []) == first
