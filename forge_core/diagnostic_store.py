"""Persist diagnostic reports independently of terminal and clipboard delivery."""

import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from forge_core.diagnostics import fit_report

REPORT_RETENTION = 30 * 86400


def scope(root: Path) -> tuple[Path, str]:
    """Locate private per-worktree storage and identify the current branch."""
    try:
        directory = subprocess.check_output(
            ["git", "rev-parse", "--absolute-git-dir"],
            cwd=root,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        directory_path = Path(tempfile.gettempdir()) / f"forge-diagnostics-{os.getuid()}"
        directory_path.mkdir(mode=0o700, exist_ok=True)
        info = directory_path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("Diagnostic directory must be private") from None
        digest = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()
        return directory_path / f"{digest}.sqlite3", "non-git"
    branch = subprocess.check_output(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root, text=True
    ).strip()
    if branch == "HEAD":
        branch = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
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
                "CREATE TABLE IF NOT EXISTS executions (branch TEXT, created REAL, payload TEXT)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS issues (branch TEXT, adapter TEXT, scope TEXT, stage TEXT, body TEXT, created REAL, resolved REAL, PRIMARY KEY(branch,adapter,scope,stage,body))"
            )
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
        # Execution metadata changes on every run; deduplicate the diagnostic
        # body without treating different commits as equivalent.
        identity = re.sub(rb"(?m)^Diagnostic log: .*\n", b"", payload)
        identity = re.sub(rb"(?m)(?<=\s)\d+\.\d+s(?=\s|$)", b"<duration>", identity)
        digest = hashlib.sha256(identity).hexdigest()
        payload = fit_report(payload, 262144)
        with self.connect() as connection:
            connection.execute("DELETE FROM reports WHERE created < ?", (now - REPORT_RETENTION,))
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
                "DELETE FROM reports WHERE created < ?", (time.time() - REPORT_RETENTION,)
            )
            rows = connection.execute(
                "SELECT payload FROM reports WHERE branch = ? "
                "ORDER BY created DESC" + (" LIMIT 1" if last else ""),
                (self.branch,),
            ).fetchall()
        return [bytes(row[0]) for row in reversed(rows)]

    def render(self, *, last: bool = False) -> bytes:
        """Combine retained reports with explicit execution boundaries."""
        return b"\n\n===== Retained diagnostic report =====\n\n".join(self.reports(last=last))

    def active(self) -> bytes:
        """Render only unresolved issues without altering historical snapshots."""
        with self.connect() as db:
            rows = db.execute(
                "SELECT adapter,scope,stage,body FROM issues WHERE branch=? AND resolved IS NULL AND created>=? ORDER BY created DESC,rowid",
                (self.branch, time.time() - 2592000),
            ).fetchall()
        if not rows:
            return b""
        lines = [f"Active diagnostics | {self.path.parent.parent.name} | {self.branch}"]
        seen = set()
        for adapter, scope, stage, body in rows:
            group = "Ruff" if stage.startswith("Ruff ") else stage
            key = (adapter, scope, group, body)
            if key in seen:
                continue
            seen.add(key)
            lines.append(f"[{adapter} / {stage} / {scope[:8]}]\n{body}")
        return ("\n\n".join(lines) + "\n").encode()

    def clear(self) -> None:
        """Clear only the current branch's diagnostic reports."""
        with self.connect() as connection:
            connection.execute("DELETE FROM executions WHERE branch=?", (self.branch,))
            connection.execute("DELETE FROM issues WHERE branch=?", (self.branch,))
            connection.execute("DELETE FROM reports WHERE branch = ?", (self.branch,))

    def history(self) -> dict[str, list[dict[str, object]]]:
        """Return execution and issue timelines for this branch."""
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            params = (self.branch, time.time() - 2592000)
            return {
                "executions": [
                    {"created": r[0], **json.loads(r[1])}
                    for r in db.execute(
                        "SELECT created,payload FROM executions WHERE branch=? AND created>=? ORDER BY created",
                        params,
                    )
                ],
                "issues": [
                    dict(r)
                    for r in db.execute(
                        "SELECT adapter,scope,stage,body,created,resolved FROM issues WHERE branch=? AND created>=? ORDER BY created",
                        params,
                    )
                ],
            }


def history_json(store: DiagnosticStore, reports: list[bytes], limit: int) -> bytes:
    """Budget serialized records, including escaping, separators and final newline."""

    def encode(value: object) -> bytes:
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()

    history = store.history()
    records: dict[str, Sequence[object]] = {
        "reports": [report.decode(errors="replace") for report in reports],
        "issues": history["issues"],
        "executions": history["executions"],
    }
    result = {"branch": store.branch, **records}
    complete = encode(result) + b"\n"
    if len(complete) <= limit:
        return complete

    kept: dict[str, list[object]] = {name: [] for name in records}
    omitted = {name: len(items) for name, items in records.items()}
    output = {"branch": store.branch, **kept, "truncated": True, "omitted": omitted}
    remaining = limit - len(encode(output)) - 1
    if remaining < 0:
        del output["branch"]
        omitted["branch"] = 1
        remaining = limit - len(encode(output)) - 1

    for name, items in records.items():
        order = list(reversed(range(len(items))))
        if name == "reports":
            order.sort(key=lambda i: b"Overall result: PASSED\n" in reports[i])
        chosen: list[tuple[int, object]] = []
        for index in order:
            item = items[index]
            cost = len(encode(item)) + bool(chosen)
            if cost > remaining and isinstance(item, str) and not chosen:
                raw = item.encode()
                budget = remaining - 2
                while budget >= 128:
                    item = fit_report(raw, budget).decode()
                    cost = len(encode(item))
                    if cost <= remaining:
                        break
                    budget = min(budget - 32, budget * remaining // cost)
            if cost <= remaining:
                chosen.append((index, item))
                remaining -= cost
                omitted[name] -= 1
        kept[name].extend(item for _, item in sorted(chosen, key=lambda pair: pair[0]))
    return encode(output) + b"\n"
