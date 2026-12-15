"""Persist diagnostic reports independently of terminal and clipboard delivery."""

import hashlib
import os
import re
import stat
import sqlite3
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def scope(root: Path) -> tuple[Path, str]:
    """Locate private per-worktree storage and identify the current branch."""
    directory = subprocess.check_output(
        ["git", "rev-parse", "--absolute-git-dir"], cwd=root, text=True
    ).strip()
    branch = subprocess.check_output(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root, text=True
    ).strip()
    if branch == "HEAD":
        branch = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True
        ).strip()
    return Path(directory) / "forge-diagnostics.sqlite3", branch


class DiagnosticStore:
    """Keep deduplicated diagnostic reports until explicit clearing or expiry."""

    def __init__(self, root: Path) -> None:
        self.path, self.branch = scope(root)
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise OSError("Diagnostic database must be a private regular file")
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
        with self.connect() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS reports ("
                "branch TEXT NOT NULL, digest TEXT NOT NULL, "
                "created REAL NOT NULL, payload BLOB NOT NULL, "
                "PRIMARY KEY (branch, digest))"
            )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Open a short-lived database connection."""
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def append(self, payload: bytes) -> None:
        """Retain a diagnostic report without overwriting earlier reports."""
        if not payload:
            return
        now = time.time()
        if len(payload) > 262144:
            payload = (
                payload[:262144]
                + b"\n[Report truncated; consult full execution log.]\n"
            )
        # Execution metadata changes on every run; deduplicate the diagnostic
        # body without treating different commits as equivalent.
        identity = re.sub(rb"(?m)^Diagnostic log: .*\n", b"", payload)
        identity = re.sub(rb"(?m)(?<=\s)\d+\.\d+s(?=\s|$)", b"<duration>", identity)
        digest = hashlib.sha256(identity).hexdigest()
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM reports WHERE created < ?", (now - 30 * 86400,)
            )
            connection.execute(
                "INSERT INTO reports VALUES (?, ?, ?, ?) ON CONFLICT(branch, digest) DO UPDATE SET created=excluded.created, payload=excluded.payload",
                (self.branch, digest, now, payload),
            )
            connection.execute(
                "DELETE FROM reports WHERE rowid IN (SELECT rowid FROM reports "
                "ORDER BY created DESC LIMIT -1 OFFSET 100)"
            )

    def reports(self, *, last: bool = False) -> list[bytes]:
        """Read reports in chronological order for the current branch."""
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM reports WHERE created < ?", (time.time() - 30 * 86400,)
            )
            rows = connection.execute(
                "SELECT payload FROM reports WHERE branch = ? "
                "ORDER BY created DESC" + (" LIMIT 1" if last else ""),
                (self.branch,),
            ).fetchall()
        return [bytes(row[0]) for row in reversed(rows)]

    def render(self, *, last: bool = False) -> bytes:
        """Combine retained reports with explicit execution boundaries."""
        return b"\n\n===== Retained diagnostic report =====\n\n".join(
            self.reports(last=last)
        )

    def clear(self) -> None:
        """Clear only the current branch's diagnostic reports."""
        with self.connect() as connection:
            connection.execute("DELETE FROM reports WHERE branch = ?", (self.branch,))
