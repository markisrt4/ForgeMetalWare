"""Independent publication recovery must not bypass unrelated reservations."""

import importlib
import sqlite3
from unittest.mock import Mock

import pytest

from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore

preflight_module = importlib.import_module("forge_release.preflight")


@pytest.mark.parametrize(
    "case",
    ["exact", "missing", "wrong-request", "wrong-run", "newer", "not-integrated", "certification"],
)
def test_retry_preflight(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    revision = "a" * 40
    previous = "b" * 40 if case == "not-integrated" else revision
    context = Mock()
    context.repository = "owner/repo"
    context.version = "0.3.0"
    context.contract_source = "forge-release.toml"
    context.contract = {"target": "main"}
    context.binding.return_value = {
        "tag": "v0.3.0",
        "publication": {"workflow": "publish.yml"},
        "certification": {"workflow": "certify.yml", "inputs": {}},
        "downstream": None,
        "artifacts": [],
    }
    provider = Mock()
    provider.repository = context.repository
    provider.base = "repos/owner/repo"
    provider.identity.return_value = {
        "full_name": context.repository,
        "id": 2,
        "owner": {"id": 1},
        "permissions": {"push": True},
        "default_branch": "main",
    }
    provider.branch_revision.side_effect = lambda branch: previous if branch == "main" else revision
    provider.releases.return_value = []
    monkeypatch.setattr(preflight_module, "hosted_plan", lambda *args: {})
    monkeypatch.setattr(preflight_module, "checkout", lambda root: revision)
    monkeypatch.setattr(
        preflight_module,
        "request",
        lambda path: (
            {"status": "identical" if previous == revision else "ahead"}
            if "/compare/" in path
            else []
        ),
    )
    monkeypatch.setattr(
        preflight_module,
        "workflow_plan",
        lambda *args: {"publish.yml": {"correlated": True}, "certify.yml": {"correlated": True}},
    )
    monkeypatch.setattr(preflight_module, "repository_language", lambda root: "python")
    monkeypatch.setattr(preflight_module, "adapters", lambda language: ["python"])
    monkeypatch.setattr(preflight_module, "release_steps", lambda *args: [])
    db = sqlite3.connect(":memory:")
    store = SQLiteExecutionStore(db)
    key = ExecutionKey("hosted-release", 1, 2, "0.3.0", "publish")
    correlation, _ = store.reserve(key)
    store.record_run(key, correlation, 17)
    if case == "newer":
        newer = ExecutionKey("hosted-release", 1, 2, "0.3.0", "publish", "17")
        store.reserve(newer)
    if case == "certification":
        store.reserve(ExecutionKey("product-certification", 1, 2, "0.3.0", "certify"))
    monkeypatch.setattr(preflight_module, "existing_database", lambda: db)
    retry = (correlation, 17)
    if case == "missing":
        retry = None
    elif case == "wrong-request":
        retry = ("wrong", 17)
    elif case == "wrong-run":
        retry = (correlation, 18)

    def check():
        return preflight_module.preflight(
            provider, {}, "release/0.3.0", revision, context=context, publication_retry=retry
        )

    if case == "exact":
        assert check()["state"] == "verified"
    else:
        with pytest.raises(ValueError, match="Existing release reservation"):
            check()
