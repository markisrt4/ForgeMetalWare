"""Shared documentation finding severity and exit status."""

import re

DOCUMENTATION_WARNING = 3


def documentation_status(findings: list[str], levels: list[str]) -> int:
    """Reserve a distinct exit code for completed checks with advisory findings."""
    for finding in findings:
        if re.search(r"(^|: )error:", finding, re.IGNORECASE):
            return 1
        message = finding.rsplit(": ", 1)[-1]
        annotation = re.search(
            r"@|\\param|parameter|argument|return|annotation", message, re.IGNORECASE
        )
        if levels[int(bool(annotation))] == "error":
            return 1
    return DOCUMENTATION_WARNING if findings else 0
