"""Authenticate GitHub webhook payloads before audit authorization."""

import hashlib
import hmac
import json
import re

from forge_audit.authorization import AuditRequest

MAX_PAYLOAD = 1024 * 1024


def pull_request(
    body: bytes,
    signature: str,
    secret: bytes,
    event: str,
    *,
    human_sender_ids: frozenset[int] = frozenset(),
) -> AuditRequest | None:
    """Extract supported pull request events from authenticated payloads."""
    if not secret or len(body) > MAX_PAYLOAD:
        raise ValueError("Invalid webhook credentials or payload size")
    expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    if not re.fullmatch(r"sha256=[0-9a-f]{64}", signature) or not hmac.compare_digest(
        expected, signature
    ):
        raise ValueError("Invalid webhook signature")
    if event != "pull_request":
        return None
    try:
        payload = json.loads(body)
        if payload["action"] not in {"opened", "reopened", "synchronize"}:
            return None
        sender = payload["sender"]
        if (
            sender["type"] != "User"
            or type(sender["id"]) is not int
            or sender["id"] not in human_sender_ids
        ):
            return None
        installation = payload["installation"]["id"]
        repository = payload["repository"]["id"]
        base = payload["pull_request"]["base"]["repo"]["id"]
        sha = payload["pull_request"]["head"]["sha"]
        base_sha = payload["pull_request"]["base"]["sha"]
        head_repo = payload["pull_request"]["head"]["repo"]["id"]
        if head_repo != repository:
            return None
        if (
            type(installation) is not int
            or type(repository) is not int
            or type(base) is not int
            or installation <= 0
            or repository <= 0
            or base != repository
            or not isinstance(sha, str)
            or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or sha == "0" * 40
            or not isinstance(base_sha, str)
            or not re.fullmatch(r"[0-9a-f]{40}", base_sha)
            or base_sha == "0" * 40
        ):
            raise ValueError("Invalid audit event identity")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid audit event") from exc
    return AuditRequest(installation, repository, sha, "changed", base_sha)
