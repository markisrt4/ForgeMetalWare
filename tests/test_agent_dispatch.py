"""Verify agent dispatch authentication, exact receipts and durable deduplication."""

import hashlib
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path
from unittest.mock import Mock

import pytest

from webhook import agent_dispatch

ROOT = Path(__file__).resolve().parents[1]
REPO = "example/OpenRoadCode"
BRANCH = "feature/noaa-rf-weather-provider"
SHA = "a" * 40
TOKEN = "a" * 43


@pytest.fixture
def service(tmp_path, monkeypatch):
    """Run the loopback HTTP handler with a mocked GitHub response."""
    monkeypatch.setattr(agent_dispatch, "TARGET", "example/central-ci")
    monkeypatch.setattr(
        agent_dispatch,
        "WORKFLOW",
        "/repos/example/central-ci/actions/workflows/ruff-quality.yml",
    )
    monkeypatch.setattr(agent_dispatch, "DISPATCH", agent_dispatch.WORKFLOW + "/dispatches")
    post = Mock(return_value={"workflow_run_id": 123})
    monkeypatch.setattr(agent_dispatch, "github", post)
    with (
        sqlite3.connect(tmp_path / "runs.sqlite3", check_same_thread=False) as db,
        HTTPServer(("127.0.0.1", 0), agent_dispatch.Handler) as server,
    ):
        db.execute(
            "CREATE TABLE agent_runs (repository TEXT, sha TEXT, branch TEXT, "
            "request_id TEXT UNIQUE, run_id INTEGER, PRIMARY KEY (repository, sha))"
        )
        server.db = db
        server.registry = tmp_path / "repositories.toml"
        server.registry.write_text(
            (ROOT / "repositories.toml")
            .read_text()
            .replace("agent_dispatch = false", "agent_dispatch = true")
        )
        server.grants = {hashlib.sha256(TOKEN.encode()).hexdigest(): [REPO, "example/libSDRForge"]}
        server.mint_token = Mock(return_value="app-token")
        thread = threading.Thread(target=server.serve_forever)
        thread.start()

        def submit(*, token=TOKEN, **fields):
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/v1/validation-runs",
                headers={"Authorization": f"Bearer {token}"},
                data=json.dumps(
                    {"repository": REPO, "branch": BRANCH, "sha": SHA} | fields
                ).encode(),
            )
            try:
                with urllib.request.urlopen(request, timeout=5) as response:
                    return response.status, json.load(response)
            except urllib.error.HTTPError as error:
                with error:
                    return error.code, json.load(error)

        try:
            yield submit, post, server.mint_token
        finally:
            server.shutdown()
            thread.join()


def test_returns_github_receipt_once(service):
    """Repeat requests reuse the original run and avoid another GitHub call."""
    submit, post, mint = service
    status, data = submit()
    assert status == 202
    assert data == {
        "repository": REPO,
        "branch": BRANCH,
        "sha": SHA,
        "run_id": 123,
        "url": "https://github.com/example/central-ci/actions/runs/123",
        "duplicate": False,
    }
    assert submit() == (200, data | {"duplicate": True})
    mint.assert_called_once_with()
    post.assert_called_once()
    path, token, payload = post.call_args.args
    assert path == agent_dispatch.DISPATCH
    assert token == "app-token"
    assert payload["ref"] == "main"
    assert payload["return_run_details"] is True
    request_id = payload["inputs"].pop("request_id")
    assert request_id
    assert payload["inputs"] == {
        "repository": "OpenRoadCode",
        "branch": BRANCH,
        "expected_sha": SHA,
        "agent_dispatch": "true",
        "apply": "false",
        "full_gate": "true",
        "report_status": "false",
    }


def test_rejects_unauthorized_or_unpinned_requests(service):
    """Caller credentials, repository enablement and a full SHA are mandatory."""
    submit, post, mint = service
    assert submit(token="b" * 43)[0] == 401
    assert submit(repository="example/libSDRForge")[0] == 403
    assert submit(branch="feature/native-adsb-map")[0] == 403
    assert submit(branch="main")[0] == 403
    assert submit(sha="a" * 12)[0] == 400
    assert submit(apply=True)[0] == 400
    post.assert_not_called()
    mint.assert_not_called()


def test_ambiguous_dispatch_cannot_be_repeated(service):
    """Preserve the correlation ID when GitHub may have accepted the request."""
    submit, post, _ = service
    post.side_effect = [TimeoutError, {"workflow_runs": []}]
    status, data = submit()
    assert status == 503
    assert data["request_id"] == post.call_args.args[2]["inputs"]["request_id"]
    assert submit() == (status, data)
    assert post.call_count == 2
    assert "/runs?" in post.call_args.args[0]


def test_retry_recovers_ambiguous_receipt(service):
    """Recover the original run after GitHub finishes indexing it."""
    submit, post, _ = service
    post.side_effect = TimeoutError
    status, data = submit()
    assert status == 503
    title = f"Forge CI / OpenRoadCode / {BRANCH} / {SHA} / {data['request_id']}"
    post.side_effect = None
    post.return_value = {
        "workflow_runs": [
            {"display_title": title + "-other", "id": 456},
            {"display_title": title, "id": 123},
        ]
    }
    status, data = submit()
    assert status == 200
    assert data["run_id"] == 123
    assert data["duplicate"] is True
    assert "/runs?" in post.call_args.args[0]
    assert submit() == (status, data)
    assert post.call_count == 2
