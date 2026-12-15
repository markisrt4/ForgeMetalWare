"""Inspect commit metadata without returning raw author information."""

from collections.abc import Iterator
from pathlib import Path

from forge_audit.git_scope import git_bytes
from forge_audit.report import Record
from forge_audit.scanner import scan_text


def commit_records(root: Path, identities: tuple[str, ...]) -> Iterator[Record]:
    """Inspect reachable commit headers and messages."""
    commits = git_bytes(root, "rev-list", "--all", "HEAD").splitlines()
    for raw_oid in commits:
        oid = raw_oid.decode("ascii")
        content = git_bytes(root, "cat-file", "commit", oid)
        headers, _, message = content.partition(b"\n\n")
        fields = [
            line
            for line in headers.splitlines()
            if line.startswith((b"author ", b"committer "))
        ]
        fields.append(message)
        for index, field in enumerate(fields, 1):
            for finding in scan_text(
                field.decode("utf-8", errors="replace"), identities
            ):
                yield Record(
                    finding.line,
                    finding.detector,
                    finding.severity,
                    f"git-metadata/{oid}/field-{index}",
                )
