"""Exercise the audit webhook trust boundary."""

import hashlib
import hmac
import json

import pytest

from forge_audit.authorization import AuditRequest
from forge_audit.webhook import pull_request


@pytest.mark.parametrize(
    ("sender_type", "sender_id", "head_id", "event", "accepted"),
    [
        ("User", 7, 2, "pull_request", True),
        ("Bot", 7, 2, "pull_request", False),
        ("User", 8, 2, "pull_request", False),
        ("User", 7, 3, "pull_request", False),
        ("User", 7, 2, "push", False),
    ],
)
def test_sender(
    sender_type: str, sender_id: int, head_id: int, event: str, accepted: bool
) -> None:
    """Accept only approved same-repository pull request events."""
    body = json.dumps(
        {
            "action": "synchronize",
            "sender": {"type": sender_type, "id": sender_id},
            "installation": {"id": 1},
            "repository": {"id": 2},
            "pull_request": {
                "head": {"repo": {"id": head_id}, "sha": "a" * 40},
                "base": {"repo": {"id": 2}, "sha": "b" * 40},
            },
        }
    ).encode()
    secret = b"test-secret"
    signature = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    result = pull_request(
        body, signature, secret, event, human_sender_ids=frozenset({7})
    )
    assert result == (
        AuditRequest(1, 2, "a" * 40, "changed", "b" * 40) if accepted else None
    )
    assert pull_request(body, signature, secret, event) is None
    with pytest.raises(ValueError):
        pull_request(body, "sha256=" + "0" * 64, secret, event)
