"""Mint and revoke narrowly scoped GitHub App installation credentials."""

import base64
import json
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from forge_audit.provision import RepositoryAccess


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Prevent forwarding credentials to another origin."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        """Reject all redirects."""
        return


def api(
    path: str, token: str, method: str, payload: dict[str, Any] | None = None
) -> Any:
    """Send an authenticated request to the fixed GitHub API origin."""
    request = urllib.request.Request(
        "https://api.github.com" + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "forge-audit",
        },
    )
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as reply:
        data = reply.read(1048577)
        if len(data) > 1048576:
            raise ValueError("Oversized GitHub response")
        return json.loads(data) if data else None


def encode(data: bytes) -> bytes:
    """Encode a JWT segment without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=")


class AppCredentials:
    """Use an existing GitHub App key without exposing it to Git subprocesses."""

    def __init__(self, client_id: str, key: Path) -> None:
        """Bind trusted App configuration."""
        self.client_id = client_id
        self.key = key

    def jwt(self) -> str:
        """Sign a short-lived App authentication assertion."""
        now = int(time.time())
        claims = {"iat": now - 30, "exp": now + 300, "iss": self.client_id}
        message = (
            encode(b'{"alg":"RS256","typ":"JWT"}')
            + b"."
            + encode(json.dumps(claims).encode())
        )
        signature = subprocess.check_output(
            ["openssl", "dgst", "-sha256", "-sign", str(self.key)],
            input=message,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return (message + b"." + encode(signature)).decode()

    def mint(self, access: RepositoryAccess) -> str:
        """Issue a contents-read token for exactly one authorized repository ID."""
        result = api(
            f"/app/installations/{access.grant.installation_id}/access_tokens",
            self.jwt(),
            "POST",
            {
                "repository_ids": [access.grant.repository_id],
                "permissions": {"contents": "read"},
            },
        )
        token = result["token"]
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise ValueError("Invalid installation token")
        try:
            repository = api(
                f"/repositories/{access.grant.repository_id}", token, "GET"
            )
            if (
                repository["id"] != access.grant.repository_id
                or repository["full_name"].casefold() != access.repository.casefold()
            ):
                raise ValueError("Repository identity mismatch")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.revoke(token)
            raise
        return token

    def mint_check(self, grant: RepositoryAccess) -> str:
        """Restrict Checks write access to one authorized repository."""
        result = api(
            f"/app/installations/{grant.grant.installation_id}/access_tokens",
            self.jwt(),
            "POST",
            {
                "repository_ids": [grant.grant.repository_id],
                "permissions": {"checks": "write"},
            },
        )
        token = result["token"]
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise ValueError("Invalid Checks token")
        return token

    def mint_dispatch(self, installation_id: int, repository_id: int) -> str:
        """Issue an Actions-write token restricted to the central repository."""
        if installation_id <= 0 or repository_id <= 0:
            raise ValueError("Invalid central repository identity")
        result = api(
            f"/app/installations/{installation_id}/access_tokens",
            self.jwt(),
            "POST",
            {
                "repository_ids": [repository_id],
                "permissions": {"actions": "write"},
            },
        )
        token = result["token"]
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise ValueError("Invalid dispatch token")
        return token

    def revoke(self, token: str) -> None:
        """Revoke the temporary installation token."""
        api("/installation/token", token, "DELETE")
