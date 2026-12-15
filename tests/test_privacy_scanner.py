"""Regression tests for redacted privacy detection."""

from forge_audit.scanner import Finding, scan_text


def test_private_identity_is_redacted() -> None:
    """Private values must not be included in findings."""
    assert scan_text("SyntheticOwner", ("syntheticowner",)) == [
        Finding(1, "private_identity", "high")
    ]


def test_reserved_addresses() -> None:
    """Documentation and loopback addresses are permitted."""
    assert not scan_text("127.0.0.1 0.0.0.0 192.0.2.10")


def test_address_candidate() -> None:
    """Private network addresses require review."""
    assert scan_text("192.168.42.17") == [Finding(1, "ipv4", "medium")]


def test_private_key_marker() -> None:
    """Private key markers are critical findings."""
    assert scan_text("-----BEGIN " + "PRIVATE KEY-----") == [
        Finding(1, "private_key", "critical")
    ]
