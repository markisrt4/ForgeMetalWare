"""Detect candidate privacy exposures without retaining matched values."""

import ipaddress
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Finding:
    """A redacted candidate exposure."""

    line: int
    detector: str
    severity: str


_PATTERNS = (
    ("email", r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"),
    ("mac", r"\b(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b"),
    ("personal_path", r"(?:/home/|/Users/|[A-Za-z]:\\Users\\)[^\s/\\]+"),
    ("hostname", r"\b(?:[\w-]+\.)+(?:local|internal|lan|home|corp)\b"),
    (
        "gps_candidate",
        r"(?i)\b(latitude|longitude|lat|lon|lng)[\"\x27]?\s*[:=]\s*([+-]?\d{1,3}\.\d{3,})(?![\w.])",
    ),
    ("vin_candidate", r"\b[A-HJ-NPR-Z0-9]{17}\b"),
    ("phone_candidate", r"(?<!\d)(?:\+1[ -]?)?\(?\d{3}\)?[ -]\d{3}[ -]\d{4}(?!\d)"),
    (
        "credential",
        r"(?i)\b(?:api[_-]?key|access[_-]?token|client[_-]?secret|password)\b[\x22\x27]?\s*[:=]\s*[\x22\x27][^\s\x22\x27]{12,}[\x22\x27]",
    ),
    ("private_key", r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"),
)
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_IPV6 = re.compile(r"(?<![\w:])[0-9a-fA-F:]*:[0-9a-fA-F:]+(?![\w:])")
_IPV6_DOCUMENTATION = ipaddress.IPv6Network("3fff::/20")
_IPV6_EXAMPLE = ipaddress.IPv6Network("2001:db8::/32")
_EXAMPLE_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
)


def scan_text(text: str, identities: tuple[str, ...] = ()) -> list[Finding]:
    """Return redacted, line-level findings for text."""
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), 1):
        for detector, pattern in _PATTERNS:
            if detector == "gps_candidate":
                if any(
                    abs(float(m[2])) <= (90 if m[1].lower().startswith("lat") else 180)
                    for m in re.finditer(pattern, line)
                ):
                    findings.append(Finding(number, detector, "medium"))
                continue
            if re.search(pattern, line):
                severity = (
                    "critical"
                    if detector in {"private_key", "credential"}
                    else "medium"
                )
                findings.append(Finding(number, detector, severity))
        if any(value and value.casefold() in line.casefold() for value in identities):
            findings.append(Finding(number, "private_identity", "high"))
        for match in _IPV4.finditer(line):
            try:
                address = ipaddress.IPv4Address(match.group())
            except ValueError:
                continue
            if address.is_loopback or address.is_unspecified:
                continue
            if any(address in network for network in _EXAMPLE_NETWORKS):
                continue
            findings.append(Finding(number, "ipv4", "medium"))
            break
        for match in _IPV6.finditer(line):
            try:
                ipv6 = ipaddress.IPv6Address(match.group())
            except ValueError:
                continue
            if (
                ipv6.is_loopback
                or ipv6.is_unspecified
                or ipv6 in _IPV6_EXAMPLE
                or ipv6 in _IPV6_DOCUMENTATION
            ):
                continue
            findings.append(Finding(number, "ipv6", "medium"))
            break
    return findings
