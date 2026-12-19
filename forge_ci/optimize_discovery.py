"""Discover reviewable include candidates within explicitly selected headers."""

from pathlib import Path
import re

from forge_ci.optimize_includes import IncludeProposal, propose_include


def discover_candidates(
    headers: list[Path], full_header: str, forward_header: str
) -> list[IncludeProposal]:
    """Find literal includes without claiming that replacement is type-safe."""
    for name in (full_header, forward_header):
        if not re.fullmatch(r"[A-Za-z0-9_./+-]+", name):
            raise ValueError("Unsupported include path")
    if not forward_header.endswith("Fwd.h") or full_header == forward_header:
        raise ValueError("Expected a distinct forward declaration header")
    pattern = re.compile(
        r'(?m)^[ \t]*#[ \t]*include[ \t]*"'
        + re.escape(full_header)
        + r'"[ \t]*\r?$'
    )
    proposals: list[IncludeProposal] = []
    for path in sorted({header.resolve() for header in headers}):
        if path.suffix not in {".h", ".hh", ".hpp", ".hxx"}:
            continue
        if path.name in {Path(full_header).name, Path(forward_header).name}:
            continue
        with path.open(encoding="utf-8", newline="") as stream:
            content = stream.read()
        if len(pattern.findall(content)) == 1:
            proposals.append(propose_include(path, full_header, forward_header))
    return proposals
