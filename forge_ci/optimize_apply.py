"""Explicit application of compiler-validated include proposals."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from forge_ci.optimize_includes import IncludeProposal
from forge_ci.optimize_validate import validate_proposals


def _replace(path: Path, content: bytes) -> None:
    """Replace one file atomically while preserving permission bits."""
    mode = path.stat().st_mode & 0o777
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".forge-optimize-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def apply_proposals(
    proposals: list[IncludeProposal],
    database: Path,
    sources: list[Path],
    *,
    compiler: str = "clang++",
) -> None:
    """Validate the batch, check for stale files, and roll back failed writes."""
    validate_proposals(proposals, database, sources, compiler=compiler)
    changes = [
        (item.path.resolve(), item.original.encode("utf-8"), item.proposed.encode("utf-8"))
        for item in proposals
    ]
    for path, original, _ in changes:
        if path.read_bytes() != original:
            raise ValueError(f"Source changed since validation: {path}")
    written: list[tuple[Path, bytes, bytes]] = []
    try:
        for path, original, proposed in changes:
            if path.read_bytes() != original:
                raise ValueError(f"Source changed before application: {path}")
            _replace(path, proposed)
            written.append((path, original, proposed))
    except (OSError, ValueError, KeyboardInterrupt) as error:
        failures: list[str] = []
        for path, original, proposed in reversed(written):
            try:
                if path.read_bytes() != proposed:
                    raise ValueError("File changed during application")
                _replace(path, original)
            except (OSError, ValueError):
                failures.append(str(path))
        if failures:
            raise RuntimeError("Rollback incomplete: " + ", ".join(failures)) from error
        raise
