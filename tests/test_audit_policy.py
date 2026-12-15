"""Verify privacy policy and safe reporting contracts."""

from pathlib import Path

import pytest

from forge_audit.policy import Policy, load_policy, safe_path


def test_threshold() -> None:
    """Medium candidates do not fail the default policy."""
    assert not Policy().fails("medium")
    assert Policy().fails("high")
    assert Policy().fails("critical")


def test_invalid_threshold() -> None:
    """Invalid severity thresholds are rejected."""
    with pytest.raises(ValueError):
        Policy("unknown")


def test_policy_file(tmp_path: Path) -> None:
    """Explicit configuration controls the failure threshold."""
    path = tmp_path / "policy.toml"
    path.write_text('[privacy]\nfail_on = "medium"\n', encoding="utf-8")
    assert load_policy(path).fails("medium")


def test_sensitive_path() -> None:
    """Known private identities are not printed in paths."""
    assert safe_path("docs/SyntheticOwner.txt", ("syntheticowner",)) == "[redacted]"
    assert safe_path("docs/guide.md", ()) == "docs/guide.md"


def test_scoped_exception(tmp_path: Path) -> None:
    """Exceptions match only the explicitly approved source location."""
    fingerprint = "a" * 64
    path = tmp_path / "policy.toml"
    path.write_text(
        "[privacy]\n"
        "[[privacy.exceptions]]\n"
        'detector = "private_identity"\n'
        'path = "docs/credits.md"\n'
        "line = 12\n"
        'reason = "Public attribution"\n'
        f'sha256 = "{fingerprint}"\n',
        encoding="utf-8",
    )
    policy = load_policy(path)
    assert policy.allows("private_identity", "docs/credits.md", 12, fingerprint)
    assert not policy.allows("private_identity", "docs/credits.md", 13, fingerprint)
    assert not policy.allows("private_identity", "other/credits.md", 12, fingerprint)
    assert not policy.allows("email", "docs/credits.md", 12, fingerprint)
    assert not policy.allows("private_identity", "docs/credits.md", 12, "b" * 64)


def test_private_key_exception() -> None:
    """Scoped exceptions cannot suppress private key findings."""
    policy = Policy(exceptions=(("private_key", "example.txt", 1, "a" * 64),))
    assert not policy.allows("private_key", "example.txt", 1, "a" * 64)
