"""Exercise the authorized audit submission boundary."""

import sqlite3
from pathlib import Path

import pytest

from forge_audit.authorization import AuditGrant, AuditRequest
from forge_audit.service import submit_audit
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import SubmissionState


def test_authorized_submission(tmp_path: Path) -> None:
    """Reject unauthorized requests before dispatch and reuse valid receipts."""
    directory = tmp_path / "1"
    directory.mkdir()
    (directory / "2.toml").write_text("[privacy]\n", encoding="utf-8")
    request = AuditRequest(1, 2, "a" * 40, "changed", "b" * 40)
    calls: list[str] = []

    def dispatch(actual: AuditRequest, correlation: str) -> int:
        """Record the immutable request delivered to the workflow transport."""
        assert actual == request
        calls.append(correlation)
        return 42

    def find_runs(actual: AuditRequest, correlation: str) -> list[int]:
        """Fail if a confirmed receipt needs external reconciliation."""
        raise AssertionError("Unexpected recovery")

    with sqlite3.connect(":memory:") as db:
        store = SQLiteExecutionStore(db)
        with pytest.raises(ValueError):
            submit_audit(
                store,
                request,
                AuditGrant(3, 2, frozenset({"changed"})),
                tmp_path,
                dispatch,
                find_runs,
            )
        assert not calls
        grant = AuditGrant(1, 2, frozenset({"changed"}))
        first = submit_audit(store, request, grant, tmp_path, dispatch, find_runs)
        assert first.state == SubmissionState.CONFIRMED
        assert first.run_id == 42
        assert (
            submit_audit(store, request, grant, tmp_path, dispatch, find_runs) == first
        )
        assert calls == [first.correlation]
        (directory / "2.toml").unlink()
        with pytest.raises(ValueError):
            submit_audit(store, request, grant, tmp_path, dispatch, find_runs)
