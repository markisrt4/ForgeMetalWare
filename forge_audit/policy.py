"""Trusted audit policy and redaction helpers."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from forge_audit.scanner import scan_text

SEVERITIES = ("low", "medium", "high", "critical")


@dataclass(frozen=True)
class Policy:
    """Audit reporting and failure threshold."""

    fail_on: str = "high"
    disabled_detectors: tuple[str, ...] = ()
    exceptions: tuple[tuple[str, str, int, str], ...] = ()

    def __post_init__(self) -> None:
        """Reject invalid severity thresholds."""
        if {"private_key", "credential"}.intersection(self.disabled_detectors):
            raise ValueError("Key and credential detection is mandatory")
        if self.fail_on not in SEVERITIES:
            raise ValueError("Invalid audit severity threshold")

    def allows(self, detector: str, path: str, line: int, fingerprint: str) -> bool:
        """Match an exact detector, repository-relative path and line."""
        return (
            detector not in {"private_key", "credential"}
            and (detector, path, line, fingerprint) in self.exceptions
        )

    def fails(self, severity: str) -> bool:
        """Return whether a finding reaches the failure threshold."""
        return SEVERITIES.index(severity) >= SEVERITIES.index(self.fail_on)


def load_policy(path: Path | None) -> Policy:
    """Load an explicitly selected trusted policy file."""
    if path is None:
        return Policy()
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    section = data.get("privacy", {})
    if not isinstance(section, dict):
        raise TypeError("Invalid privacy policy")
    threshold = section.get("fail_on", "high")
    disabled = section.get("disabled_detectors", [])
    if not isinstance(threshold, str) or not isinstance(disabled, list):
        raise TypeError("Invalid privacy policy")
    if not all(isinstance(item, str) for item in disabled):
        raise ValueError("Invalid detector list")
    exceptions = section.get("exceptions", [])
    if not isinstance(exceptions, list):
        raise TypeError("Invalid audit exceptions")
    rules: list[tuple[str, str, int, str]] = []
    for rule in exceptions:
        if not isinstance(rule, dict):
            raise TypeError("Invalid audit exception")
        detector = rule.get("detector")
        source = rule.get("path")
        line = rule.get("line")
        reason = rule.get("reason")
        fingerprint = rule.get("sha256")
        if (
            not isinstance(detector, str)
            or not detector
            or detector in {"private_key", "credential"}
            or not isinstance(source, str)
            or not source
            or source.startswith("/")
            or any(part in ("", ".", "..") for part in source.split("/"))
            or type(line) is not int
            or line < 1
            or not isinstance(reason, str)
            or not reason.strip()
            or not isinstance(fingerprint, str)
            or not re.fullmatch(r"[0-9a-f]{64}", fingerprint)
        ):
            raise ValueError("Invalid audit exception")
        rules.append((detector, source, line, fingerprint))
    return Policy(threshold, tuple(disabled), tuple(rules))


def safe_path(path: str, identities: tuple[str, ...]) -> str:
    """Hide candidate identifiers in relative file paths."""
    if scan_text(path, identities) or any(ord(char) < 32 for char in path):
        return "[redacted]"
    return path
