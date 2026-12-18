"""Compile candidate include changes without editing consumer sources."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from forge_ci.optimize_compile_db import compilation_context
from forge_ci.optimize_includes import IncludeProposal


def validate_proposal(
    proposal: IncludeProposal,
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
    target = proposal.path.resolve()
    with target.open(encoding="utf-8", newline="") as stream:
        if stream.read() != proposal.original:
            raise ValueError("Source changed since proposal creation")
    with TemporaryDirectory(prefix="forge-optimize-") as temporary:
        directory = Path(temporary)
        replacement = directory / target.name
        replacement.write_bytes(proposal.proposed.encode("utf-8"))
        overlay = directory / "overlay.json"
        overlay.write_text(
            json.dumps(
                {
                    "version": 0,
                    "use-external-names": False,
                    "roots": [
                        {
                            "type": "file",
                            "name": str(target),
                            "external-contents": str(replacement),
                        }
                    ],
                }
            ),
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
