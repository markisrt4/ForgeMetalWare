"""Publish fixed audit conclusions without exposing private findings."""

from collections.abc import Callable
from typing import Any

from forge_audit.authorization import AuditGrant, AuditRequest, check_result


def publish(
    request: AuditRequest,
    grant: AuditGrant,
    status: int,
    send: Callable[[int, dict[str, Any]], None],
) -> None:
    """Publish only a fixed conclusion to the authorized repository."""
    if (
        request.installation_id != grant.installation_id
        or request.repository_id != grant.repository_id
        or request.scope not in grant.scopes
        or status not in {0, 1, 2}
    ):
        raise ValueError("Unauthorized check publication")
    result = check_result(status)
    send(
        request.repository_id,
        {
            "name": "Forge Audit",
            "head_sha": request.sha,
            "status": "completed",
            "conclusion": result["conclusion"],
            "output": {"title": "Forge Audit", "summary": result["summary"]},
        },
    )
