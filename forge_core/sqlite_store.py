"""SQLite implementation of shared execution persistence."""

import sqlite3
import uuid
from dataclasses import replace

from forge_core.persistence import ExecutionKey, ExecutionTenant


class SQLiteExecutionStore:
    """Persist capability-scoped reservations using a caller-owned connection."""

    def __init__(self, db: sqlite3.Connection) -> None:
        """Initialize the shared execution schema without changing legacy tables."""
        self._db = db
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS forge_executions_v1 ("
                "capability TEXT NOT NULL, installation_id INTEGER NOT NULL, "
                "repository_id INTEGER NOT NULL, sha TEXT NOT NULL, "
                "scope TEXT NOT NULL, base_sha TEXT NOT NULL, "
                "request_id TEXT NOT NULL UNIQUE, run_id INTEGER, "
                "PRIMARY KEY (capability, installation_id, repository_id, "
                "sha, scope, base_sha))"
            )

    def reserve(self, key: ExecutionKey) -> tuple[str, bool]:
        """Atomically reserve an execution or return its existing correlation."""
        values = (
            key.capability,
            key.installation_id,
            key.repository_id,
            key.sha,
            key.scope,
            key.base_sha,
        )
        with self._db:
            inserted = self._db.execute(
                "INSERT INTO forge_executions_v1 VALUES (?, ?, ?, ?, ?, ?, ?, NULL) "
                "ON CONFLICT(capability, installation_id, repository_id, sha, "
                "scope, base_sha) DO NOTHING",
                (*values, str(uuid.uuid4())),
            ).rowcount
            row = self._db.execute(
                "SELECT request_id FROM forge_executions_v1 WHERE capability=? "
                "AND installation_id=? AND repository_id=? AND sha=? "
                "AND scope=? AND base_sha=?",
                values,
            ).fetchone()
        if row is None:
            raise RuntimeError("Execution reservation unavailable")
        return str(row[0]), inserted == 1

    def record_run(self, tenant: ExecutionTenant, correlation: str, run_id: int) -> None:
        """Persist a receipt without replacing an existing external run ID."""
        if run_id <= 0:
            raise ValueError("Invalid execution run ID")
        with self._db:
            changed = self._db.execute(
                "UPDATE forge_executions_v1 SET run_id=? WHERE request_id=? "
                "AND capability=? AND installation_id=? AND repository_id=? "
                "AND (run_id IS NULL OR run_id=?)",
                (
                    run_id,
                    correlation,
                    tenant.capability,
                    tenant.installation_id,
                    tenant.repository_id,
                    run_id,
                ),
            ).rowcount
            if changed != 1:
                raise ValueError("Unknown or conflicting execution receipt")

    def receipt(self, tenant: ExecutionTenant, correlation: str) -> int | None:
        """Return the recorded workflow ID for an existing reservation."""
        row = self._db.execute(
            "SELECT run_id FROM forge_executions_v1 WHERE request_id=? "
            "AND capability=? AND installation_id=? AND repository_id=?",
            (
                correlation,
                tenant.capability,
                tenant.installation_id,
                tenant.repository_id,
            ),
        ).fetchone()
        if row is None:
            raise ValueError("Unknown execution reservation")
        return None if row[0] is None else int(row[0])

    def related(self, key: ExecutionKey) -> list[tuple[ExecutionKey, str, int | None]]:
        """Inspect immutable attempts in the same scope, including older revisions."""
        rows = self._db.execute(
            "SELECT base_sha, request_id, run_id FROM forge_executions_v1 "
            "WHERE capability=? AND installation_id=? AND repository_id=? AND sha=? AND scope=? "
            "ORDER BY rowid",
            (key.capability, key.installation_id, key.repository_id, key.sha, key.scope),
        )
        return [
            (
                replace(key, base_sha=str(base)),
                str(correlation),
                None if run_id is None else int(run_id),
            )
            for base, correlation, run_id in rows
        ]
