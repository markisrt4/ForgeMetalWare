"""Compile candidate include changes without editing consumer sources."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from forge_ci.optimize_compile_db import compilation_context
from forge_ci.optimize_includes import IncludeProposal


def validate_proposals(
    proposals: list[IncludeProposal],
    database: Path,
    sources: list[Path],
    *,
    compiler: str = "clang++",
    timeout: int = 120,
) -> None:
    """Check baseline and proposed syntax for explicitly selected sources.

    Successful syntax checks are evidence, not proof of API or ABI safety.
    """
    if not sources:
        raise ValueError("At least one translation unit is required")
    if not proposals:
        raise ValueError("At least one proposal is required")
    targets: set[Path] = set()
    with TemporaryDirectory(prefix="forge-optimize-") as temporary:
        directory = Path(temporary)
        roots: list[dict[str, str]] = []
        for index, proposal in enumerate(proposals):
            target = proposal.path.resolve()
            if target in targets:
                raise ValueError("Duplicate proposal target")
            targets.add(target)
            with target.open(encoding="utf-8", newline="") as stream:
                if stream.read() != proposal.original:
                    raise ValueError("Source changed since proposal creation")
            replacement = directory / f"{index}-{target.name}"
            replacement.write_bytes(proposal.proposed.encode("utf-8"))
            roots.append(
                {
                    "type": "file",
                    "name": str(target),
                    "external-contents": str(replacement),
                }
            )
        overlay = directory / "overlay.json"
        overlay.write_text(
            json.dumps({"version": 0, "use-external-names": False, "roots": roots}),
            encoding="utf-8",
        )
        for source in sources:
            cwd, flags = compilation_context(database, source)
            command = [compiler, *flags, "-fsyntax-only", str(source.resolve())]
            subprocess.run(command, cwd=cwd, check=True, timeout=timeout)
            subprocess.run(
                [*command, "-ivfsoverlay", str(overlay)],
                cwd=cwd,
                check=True,
                timeout=timeout,
            )


def validate_proposal(
    proposal: IncludeProposal,
    database: Path,
    sources: list[Path],
    *,
    compiler: str = "clang++",
    timeout: int = 120,
) -> None:
    """Validate a single candidate through the combined overlay engine."""
    validate_proposals([proposal], database, sources, compiler=compiler, timeout=timeout)
