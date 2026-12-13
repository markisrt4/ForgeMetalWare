"""Verify central GitHub audit transport contracts."""

from typing import Any

from forge_audit.authorization import AuditRequest
from forge_audit.github_transport import GitHubAuditTransport


def test_transport() -> None:
    """Dispatch only identifiers and reconcile exact workflow titles."""
    request = AuditRequest(1, 2, "a" * 40, "changed", "b" * 40)
    calls: list[tuple[str, dict[str, Any] | None]] = []
    title = GitHubAuditTransport.title(request, "correlation")

    def github(path: str, token: str, payload: dict[str, Any] | None) -> Any:
        """Simulate the trusted GitHub API transport."""
        assert token == "test-token"
        calls.append((path, payload))
        if payload is not None:
            return {"workflow_run_id": 42}
        return {
            "workflow_runs": [
                {"id": 42, "display_title": title},
                {"id": 43, "display_title": title + "-other"},
            ]
        }

    transport = GitHubAuditTransport(
        "example/central", "main", lambda: "test-token", github
    )
    assert transport.dispatch(request, "correlation") == 42
    path, payload = calls[0]
    assert path == "/repos/example/central/actions/workflows/forge-audit.yml/dispatches"
    assert payload is not None
    assert payload["ref"] == "main"
    assert payload["inputs"] == {
        "installation_id": "1",
        "repository_id": "2",
        "expected_sha": "a" * 40,
        "base_sha": "b" * 40,
        "scope": "changed",
        "request_id": "correlation",
    }
    assert transport.find_runs(request, "correlation") == [42]
    assert transport.find_runs(request, "missing") == []
