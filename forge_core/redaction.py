"""Remove terminal controls and credentials from provider diagnostics."""

import os
import re

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
SECRET = re.compile(
    r"(?i)(github_pat_[\w]+|gh[pousr]_[\w]+|"
    r"(?:authorization|password|token|secret|api[_-]?key)\s*[:=]\s*[^\s]+)"
)


def sanitize(value: str) -> str:
    """Remove terminal controls and common credential patterns."""
    value = ANSI.sub("", value)
    for key, secret in os.environ.items():
        if len(secret) >= 8 and re.search(r"(?i)token|password|secret|api_key", key):
            value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"(?i)bearer\s+[^\s]+", "[REDACTED]", value)
    value = re.sub(r"https?://[^/\s@]+@", "https://[REDACTED]@", value)
    value = SECRET.sub("[REDACTED]", value)
    return "".join(c for c in value if c in "\n\t" or c.isprintable())
