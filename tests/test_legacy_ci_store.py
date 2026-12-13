"""Verify compatibility with existing CI dispatch databases."""

import sqlite3

import pytest

from forge_core.legacy_ci_store import CIReservation, LegacyCIStore


def test_existing_records() -> None:
    """Read existing records without replacing their original branch or receipt."""
    with sqlite3.connect(":memory:") as db:
        db.execute(
            "CREATE TABLE agent_runs (repository TEXT NOT NULL, sha TEXT NOT NULL, "
            "branch TEXT NOT NULL, request_id TEXT NOT NULL UNIQUE, "
            "run_id INTEGER, PRIMARY KEY (repository, sha))"
        )
        db.execute(
            "INSERT INTO agent_runs VALUES (?, ?, ?, ?, ?)",
            ("example/project", "a" * 40, "main", "original", 42),
        )
        store = LegacyCIStore(db)
        assert store.lookup("example/project", "a" * 40) == CIReservation(
            "main", "original", 42
        )
        assert not store.reserve("example/project", "a" * 40, "other", "new")
        store.reject("original")
        assert store.lookup("example/project", "a" * 40) is not None
        with pytest.raises(ValueError):
            store.record_run("original", 43)


def test_pending_reservations() -> None:
    """Release rejected requests and preserve confirmed receipts."""
    with sqlite3.connect(":memory:") as db:
        store = LegacyCIStore(db)
        assert store.reserve("example/project", "a" * 40, "main", "first")
        store.reject("first")
        assert store.lookup("example/project", "a" * 40) is None
        assert store.reserve("example/project", "a" * 40, "main", "second")
        store.record_run("second", 42)
        store.record_run("second", 42)
        assert store.lookup("example/project", "a" * 40) == CIReservation(
            "main", "second", 42
        )
