"""Transport audit requests to a trusted central GitHub workflow."""

import re
from collections.abc import Callable
from typing import Any

from forge_audit.authorization import AuditRequest


class GitHubAuditTransport:
    """Dispatch only to a configured central workflow using injected authentication."""

    def __init__(
        self,
        repository: str,
        ref: str,
        mint_token: Callable[[], str],
        github: Callable[[str, str, dict[str, Any] | None], Any],
    ) -> None:
        """Bind trusted central repository configuration and API transport."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("Invalid central repository")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,254}", ref):
            raise ValueError("Expected trusted workflow branch or tag")
        self._workflow = f"/repos/{repository}/actions/workflows/forge-audit.yml"
        self._ref = ref
        self._mint_token = mint_token
        self._github = github

    @staticmethod
    def title(request: AuditRequest, correlation: str) -> str:
        """Construct an exact non-sensitive workflow correlation title."""
        return (
            f"Forge Audit / {request.installation_id} / {request.repository_id}"
            f" / {request.sha} / {request.scope} / {correlation}"
        )

    def dispatch(self, request: AuditRequest, correlation: str) -> int:
        """Submit immutable audit identifiers without sending private policy data."""
        result = self._github(
            f"{self._workflow}/dispatches",
            self._mint_token(),
            {
                "ref": self._ref,
                "return_run_details": True,
                "inputs": {
                    "installation_id": str(request.installation_id),
                    "repository_id": str(request.repository_id),
                    "expected_sha": request.sha,
                    "base_sha": request.base_sha or "",
                    "scope": request.scope,
                    "request_id": correlation,
                },
            },
        )
        run_id = result["workflow_run_id"]
        if type(run_id) is not int or run_id <= 0:
            raise ValueError("Invalid audit workflow receipt")
        return run_id

    def find_runs(self, request: AuditRequest, correlation: str) -> list[int]:
        """Find exact correlation matches without treating absence as rejection."""
        result = self._github(
            f"{self._workflow}/runs?event=workflow_dispatch&per_page=100",
            self._mint_token(),
            None,
        )
        title = self.title(request, correlation)
        return [
            run["id"]
            for run in result["workflow_runs"]
            if run["display_title"] == title
        ]
