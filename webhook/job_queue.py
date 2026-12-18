"""! @brief Durable independent validation requests."""

import re
import sqlite3
from pathlib import Path

REPOSITORIES = frozenset(
    {"OpenRoadCode", "libSDRForge", "libNetworkForge", "libMusicForge", "forge-ci"}
)


def connect(path: Path) -> sqlite3.Connection:
    """! @brief Open the persistent queue."""
    db = sqlite3.connect(path, timeout=15, isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY,
            repository TEXT NOT NULL,
            branch TEXT NOT NULL,
            revision TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'queued',
            created INTEGER NOT NULL DEFAULT (unixepoch()),
            UNIQUE(repository, branch, revision)
        )
        """)
    return db


def enqueue(db: sqlite3.Connection, repository: str, branch: str, revision: str) -> int:
    """! @brief Submit an idempotent exact-revision validation request."""
    if repository not in REPOSITORIES or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Invalid repository or revision")
    if not branch or len(branch) > 255 or any(ord(c) < 33 for c in branch):
        raise ValueError("Invalid branch")
    db.execute(
        "INSERT OR IGNORE INTO jobs(repository, branch, revision) VALUES (?, ?, ?)",
        (repository, branch, revision),
    )
    row = db.execute(
        "SELECT id FROM jobs WHERE repository=? AND branch=? AND revision=?",
        (repository, branch, revision),
    ).fetchone()
    return int(row[0])


def claim(db: sqlite3.Connection) -> tuple[int, str, str, str] | None:
    """! @brief Atomically claim the next job if no job is running."""
    row = db.execute("""
        UPDATE jobs SET state='running'
        WHERE id=(SELECT id FROM jobs WHERE state='queued' ORDER BY id LIMIT 1)
          AND NOT EXISTS (SELECT 1 FROM jobs WHERE state='running')
        RETURNING id, repository, branch, revision
        """).fetchone()
    if row is None:
        return None
    return int(row[0]), str(row[1]), str(row[2]), str(row[3])


def finish(db: sqlite3.Connection, job_id: int, state: str) -> None:
    """! @brief Record a terminal outcome for a claimed job."""
    if state not in {"success", "failure", "error", "superseded"}:
        raise ValueError("Invalid terminal state")
    result = db.execute("UPDATE jobs SET state=? WHERE id=? AND state='running'", (state, job_id))
    if result.rowcount != 1:
        raise ValueError("Job is not running")


def recover_interrupted(db: sqlite3.Connection) -> int:
    """! @brief Mark interrupted jobs as errors while holding the exclusive worker lock."""
    result = db.execute("UPDATE jobs SET state='error' WHERE state='running'")
    return result.rowcount


def retry(db: sqlite3.Connection, logs: Path, job_id: int) -> None:
    """! @brief Archive an infrastructure failure and atomically requeue it."""
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row != ("error",):
            raise ValueError("Only infrastructure errors may be retried")
        log = logs / f"{job_id}.log"
        attempt = 1
        while (logs / f"{job_id}-attempt-{attempt}.log").exists():
            attempt += 1
        if log.exists():
            log.rename(logs / f"{job_id}-attempt-{attempt}.log")
        db.execute("UPDATE jobs SET state='queued' WHERE id=?", (job_id,))
        db.commit()
    except BaseException:
        db.rollback()
        raise
