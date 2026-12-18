"""Prepare explicit include replacements for review, without modifying sources."""

import difflib
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class IncludeProposal:
    """An explicit candidate requiring consumer compilation and API review."""

    path: Path
    original: str
    proposed: str

    def preview(self) -> str:
        """Return a unified diff for review."""
        return "".join(
            difflib.unified_diff(
                self.original.splitlines(keepends=True),
                self.proposed.splitlines(keepends=True),
                fromfile=str(self.path),
                tofile=str(self.path),
            )
        )


def propose_include(path: Path, full_header: str, forward_header: str) -> IncludeProposal:
    """Propose one literal include replacement; do not infer type safety."""
    for name in (full_header, forward_header):
        if not re.fullmatch(r"[A-Za-z0-9_./+-]+", name):
            raise ValueError("Unsupported include path")
    if not forward_header.endswith("Fwd.h") or full_header == forward_header:
        raise ValueError("Expected a distinct forward declaration header")
    with path.open(encoding="utf-8", newline="") as stream:
        original = stream.read()
    pattern = re.compile(
        r'(?m)^([ \t]*#[ \t]*include[ \t]*)"' + re.escape(full_header) + r'"([ \t]*\r?)$'
    )
    proposed, count = pattern.subn(
        lambda match: f'{match[1]}"{forward_header}"{match[2]}', original
    )
    if count != 1:
        raise ValueError("Expected exactly one matching literal include")
    return IncludeProposal(path, original, proposed)
