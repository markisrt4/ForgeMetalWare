"""Verify public audit check payloads."""

from typing import Any

import pytest

from forge_audit.authorization import AuditGrant, AuditRequest
from forge_audit.checks import publish


@pytest.mark.parametrize("status", [0, 1, 2])
def test_publish(status: int) -> None:
    """Publish only fixed output to the granted repository."""
    request = AuditRequest(1, 2, "a" * 40, "full")
    calls: list[tuple[int, dict[str, Any]]] = []

    def send(repository: int, payload: dict[str, Any]) -> None:
        """Capture public output."""
        calls.append((repository, payload))

    publish(request, AuditGrant(1, 2, frozenset({"full"})), status, send)
    assert calls[0][0] == 2
    assert calls[0][1]["head_sha"] == request.sha
    assert calls[0][1]["conclusion"] == ("success" if status == 0 else "failure")
    assert set(calls[0][1]["output"]) == {"title", "summary"}
    with pytest.raises(ValueError):
        publish(request, AuditGrant(1, 3, frozenset({"full"})), status, send)
    assert len(calls) == 1
