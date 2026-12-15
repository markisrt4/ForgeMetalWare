"""Protect audit coverage and scheduled execution isolation."""

import sqlite3
from pathlib import Path

import pytest

from forge_audit.authorization import AuditGrant
from forge_audit.policy import Policy
from forge_audit.safe_read import read_tracked
from forge_audit.scanner import scan_text
from forge_audit.scheduling import submit_batch
from forge_core.sqlite_store import SQLiteExecutionStore


def test_ranges_and_policy() -> None:
    """Reject out-of-range coordinates and disabled private key checks."""
    assert not scan_text("lat=90.001 lon=-180.100")
    assert scan_text('"latitude": -90.000')[0].detector == "gps_candidate"
    with pytest.raises(ValueError):
        Policy(disabled_detectors=("private_key",))


def test_parent_link(tmp_path: Path) -> None:
    """Reject symlinked directories even when the target remains in the checkout."""
    (tmp_path / "file").write_text("data")
    (tmp_path / "alias").symlink_to(tmp_path)
    with pytest.raises(OSError):
        read_tracked(tmp_path, b"alias/file")


def test_schedule(tmp_path: Path) -> None:
    """Retry the same slot without dispatching twice and rescan the next slot."""
    store = SQLiteExecutionStore(sqlite3.connect(":memory:"))
    (tmp_path / "1").mkdir()
    (tmp_path / "1/2.toml").touch()
    grants = [AuditGrant(1, 2, frozenset({"full"}))]
    runs = [7, 8]
    for slot in (1, 1, 2):
        result = submit_batch(
            store,
            grants,
            tmp_path,
            lambda _: "a" * 40,
            lambda *_: runs.pop(0),
            lambda *_: [],
            occurrence=slot,
        )
        assert result[0].run_id == 6 + slot
