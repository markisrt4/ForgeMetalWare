"""Authenticated maintenance history for diagnostics only."""

import hashlib
import os
import re
import sqlite3
import stat
import time
from pathlib import Path

from forge_ci.publish import correction_fingerprints, existing_snapshot, git, status
from forge_core.diagnostic_store import REPORT_RETENTION
from forge_release.evidence import fingerprint, latest, record

_KIND = "maintenance-retained"
_ERRORS = (OSError, ValueError, TypeError, sqlite3.Error, OverflowError, RecursionError)


def checkout_head(root: Path) -> tuple[bytes, bytes]:
    """Use the same revision and branch for planning and recovery."""
    return (
        git(root, "rev-parse", "HEAD").strip(),
        git(root, "rev-parse", "--abbrev-ref", "HEAD").strip(),
    )


def _scope(root: Path) -> str:
    """Identify a local repository even without a configured upstream."""
    common = Path(os.fsdecode(git(root, "rev-parse", "--git-common-dir").rstrip(b"\n")))
    repository = (root / common).resolve(strict=True)
    info = repository.stat()
    return fingerprint(
        {
            "repository": str(repository),
            "device": info.st_dev,
            "inode": info.st_ino,
            "worktree": str(root.resolve()),
            "remotes": hashlib.sha256(git(root, "remote", "-v")).hexdigest(),
        }
    )


def _log_identity(name: str) -> list[int]:
    """Never follow a substituted link or advertise a replaced stage log."""
    info = Path(name).lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("Unsafe diagnostic log")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def retain(
    root: Path,
    head: tuple[bytes, bytes],
    initial: tuple[bytes, bytes] | None,
    expected: tuple[bytes, bytes],
    patch: bytes,
    result: int | None,
    log: str | None,
) -> bool:
    """Sign the checked candidate, never a later sample of arbitrary edits."""
    try:
        identity = None
        if log:
            try:
                identity = _log_identity(log)
            except (OSError, ValueError):
                log = None
        record(
            _KIND,
            _scope(root),
            {
                "revision": head[0].decode(),
                "branch": os.fsdecode(head[1]),
                "porcelain": hashlib.sha256(expected[0].rpartition(b"\0")[0]).hexdigest(),
                "snapshot": correction_fingerprints(*expected),
                "correction": hashlib.sha256(patch).hexdigest(),
                "mixed": bool(initial and not initial[0].startswith(b"\0")),
                "result": result,
                "log": log,
                "log_identity": identity,
            },
        )
    except _ERRORS:
        return False
    return True


def recovery(root: Path) -> str:
    """Explain a blocker without granting permission to proceed."""
    unknown = "Changes unverified. No matching authenticated Forge CI correction evidence."
    try:
        receipt = latest(_KIND, _scope(root), authenticated_only=True)
        if not receipt:
            return unknown
        head = checkout_head(root)
        observed = receipt.get("observed")
        result = receipt.get("result")
        if (
            not isinstance(observed, (int, float))
            or not 0 <= time.time() - observed <= REPORT_RETENTION
            or "result" not in receipt
            or (result is not None and type(result) is not int)
            or type(receipt.get("mixed")) is not bool
            or not re.fullmatch("[a-f0-9]{64}", receipt.get("correction", ""))
            or receipt.get("revision") != head[0].decode()
            or receipt.get("branch") != os.fsdecode(head[1])
            or receipt.get("porcelain") != hashlib.sha256(status(root)).hexdigest()
            or receipt.get("snapshot") != correction_fingerprints(*existing_snapshot(root))
            or checkout_head(root) != head
        ):
            return unknown
        detail = (
            "Snapshot matches retained Forge CI corrections plus pre-existing changes."
            if receipt["mixed"]
            else "Changes match retained Forge CI corrections."
        )
        outcome = "skipped (fix only)" if result is None else "passed"
        if result:
            outcome = f"failed ({result})"
        lines = [detail, f"Previous qualification: {outcome}"]
        if result is not None:
            log = receipt.get("log")
            try:
                if not isinstance(log, str) or _log_identity(log) != receipt.get("log_identity"):
                    log = None
            except (OSError, ValueError):
                log = None
            lines.append(f"Diagnostic log: {log or 'unavailable'}")
        return "\n".join(lines)
    except _ERRORS:
        return unknown
