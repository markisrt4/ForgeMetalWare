"""Compatibility persistence adapter for existing CI dispatch records."""

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class CIReservation:
    """Existing CI reservation with its original branch and receipt."""

    branch: str
    correlation: str
    run_id: int | None


class LegacyCIStore:
    """Preserve the deployed CI schema and repository revision identity."""

    def __init__(self, db: sqlite3.Connection) -> None:
        """Bind a caller-owned connection and initialize the legacy schema."""
        self._db = db
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS agent_runs ("
                "repository TEXT NOT NULL, sha TEXT NOT NULL, branch TEXT NOT NULL, "
                "request_id TEXT NOT NULL UNIQUE, run_id INTEGER, "
                "PRIMARY KEY (repository, sha))"
            )

    def lookup(self, repository: str, sha: str) -> CIReservation | None:
        """Retrieve the original reservation without altering its identity."""
        row = self._db.execute(
            "SELECT branch, request_id, run_id FROM agent_runs "
            "WHERE repository=? AND sha=?",
            (repository, sha),
        ).fetchone()
        if row is None:
            return None
        return CIReservation(
            str(row[0]), str(row[1]), None if row[2] is None else int(row[2])
        )

    def reserve(self, repository: str, sha: str, branch: str, correlation: str) -> bool:
        """Reserve a revision while preserving existing duplicate semantics."""
        with self._db:
            return (
                self._db.execute(
                    "INSERT OR IGNORE INTO agent_runs VALUES (?, ?, ?, ?, NULL)",
                    (repository, sha, branch, correlation),
                ).rowcount
                == 1
            )

    def reject(self, correlation: str) -> None:
        """Release only an unconfirmed reservation after definite rejection."""
        with self._db:
            self._db.execute(
                "DELETE FROM agent_runs WHERE request_id=? AND run_id IS NULL",
                (correlation,),
            )

    def record_run(self, correlation: str, run_id: int) -> None:
        """Record a confirmed receipt without overwriting a different receipt."""
        if run_id <= 0:
            raise ValueError("Invalid CI run ID")
        with self._db:
            changed = self._db.execute(
                "UPDATE agent_runs SET run_id=? WHERE request_id=? "
                "AND (run_id IS NULL OR run_id=?)",
                (run_id, correlation, run_id),
            ).rowcount
            if changed != 1:
                raise ValueError("Unknown or conflicting CI receipt")
