"""Preserve release reservations while recovering a proven pre-publication failure."""

import sqlite3
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_core.persistence import ExecutionKey, ExecutionTenant
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_release.publication import publication_key, publish_hosted

OLD = "a" * 40
NEW = "b" * 40
KEY = ExecutionKey("hosted-release", 1, 2, "0.12.3", "publish", NEW)
TENANT = ExecutionTenant("hosted-release", 1, 2)


def failed_attempt(store: SQLiteExecutionStore, *, base_sha: str = "") -> Mock:
    """Model the existing durable receipt and its exact remote workflow."""
    old = replace(KEY, base_sha=base_sha)
    correlation, _ = store.reserve(old)
    store.record_run(TENANT, correlation, 42)
    provider = Mock()
    provider.run.return_value = {
        "id": 42,
        "repository": {"id": 2},
        "head_repository": {"id": 2},
        "head_sha": OLD,
        "head_branch": "main",
        "path": ".github/workflows/package-release.yml",
        "event": "workflow_dispatch",
        "display_title": f"Forge release / {correlation}",
        "status": "completed",
        "conclusion": "failure",
    }
    provider.jobs.return_value = [
        {"name": "package / candidate", "status": "completed", "conclusion": "failure"},
        {"name": "publish", "status": "completed", "conclusion": "skipped"},
        {"name": "certify", "status": "completed", "conclusion": "skipped"},
    ]
    return provider


@pytest.mark.parametrize("base_sha", ["", OLD])
def test_proven_failure_can_qualify_new_revision(base_sha: str) -> None:
    with sqlite3.connect(":memory:") as db:
        store = SQLiteExecutionStore(db)
        provider = failed_attempt(store, base_sha=base_sha)
        assert publication_key(store, provider, KEY) == KEY
        assert len(store.related(KEY)) == 1
        assert store.related(KEY)[0][2] == 42
        assert publication_key(store, provider, replace(KEY, base_sha=OLD)) == replace(
            KEY, base_sha=base_sha
        )


@pytest.mark.parametrize(
    "state", ["active", "published", "unknown", "wrong_repository", "cancelled"]
)
def test_unsafe_recovery_is_blocked(state: str) -> None:
    with sqlite3.connect(":memory:") as db:
        store = SQLiteExecutionStore(db)
        provider = failed_attempt(store)
        if state == "active":
            provider.run.return_value["status"] = "in_progress"
        elif state == "published":
            provider.jobs.return_value[1]["conclusion"] = "success"
        elif state == "unknown":
            provider.jobs.return_value.pop()
        elif state == "cancelled":
            provider.run.return_value["conclusion"] = "cancelled"
        else:
            provider.run.return_value["head_repository"]["id"] = 99
        with pytest.raises(ValueError, match="Earlier publication"):
            publication_key(store, provider, KEY)
        assert len(store.related(KEY)) == 1
        provider.dispatch.assert_not_called()


@pytest.mark.parametrize("base_sha", ["", OLD, NEW])
def test_pending_receipt_never_resubmitted(base_sha: str) -> None:
    with sqlite3.connect(":memory:") as db:
        store = SQLiteExecutionStore(db)
        old = replace(KEY, base_sha=base_sha)
        store.reserve(old)
        provider = Mock()
        if base_sha == OLD:
            with pytest.raises(ValueError, match="unresolved"):
                publication_key(store, provider, KEY)
        else:
            assert publication_key(store, provider, KEY) == old
        provider.run.assert_not_called()
        provider.dispatch.assert_not_called()


def test_new_candidate_keeps_old_receipt_and_dispatches_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.sqlite3"
    with sqlite3.connect(path) as db:
        provider = failed_attempt(SQLiteExecutionStore(db))
    provider.repository = "example/platform"
    provider.base = "repos/example/platform"
    provider.revision.return_value = NEW
    provider.identity.return_value = {"owner": {"id": 1}, "id": 2}
    provider.dispatch.return_value = 43
    monkeypatch.setattr("forge_release.publication.database", lambda: sqlite3.connect(path))
    monkeypatch.setattr("forge_release.publication.require_local", Mock())
    monkeypatch.setattr("forge_release.publication.record", Mock())
    monkeypatch.setattr("forge_release.publication.request", Mock(return_value=[]))
    monkeypatch.setattr(
        "forge_release.publication.workflow_schema",
        Mock(return_value={"inputs": {"hosted_candidate": {}}}),
    )
    monkeypatch.setattr(
        "forge_release.publication.monitor", Mock(return_value={"state": "pending"})
    )

    report = publish_hosted(provider, NEW, "0.12.3", 1, True)
    assert report["run_id"] == 43
    old_run = provider.run.return_value
    new_run = dict(
        old_run,
        id=43,
        head_sha=NEW,
        display_title=f"Forge release / {report['request']}",
        status="in_progress",
        conclusion=None,
    )
    provider.run.side_effect = lambda number: old_run if number == 42 else new_run
    assert publish_hosted(provider, NEW, "0.12.3", 1, True)["run_id"] == 43
    provider.dispatch.assert_called_once()
    with sqlite3.connect(path) as db:
        assert [row[2] for row in SQLiteExecutionStore(db).related(KEY)] == [42, 43]
