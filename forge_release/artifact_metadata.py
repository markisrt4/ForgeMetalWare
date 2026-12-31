"""Shared product provenance and legacy distribution checksum generation."""

import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.cli import version_tuple
from forge_release.contracts import branch, name, workflow
from forge_release.registry import valid_repository

MANIFEST = "forge-provenance.json"
CHECKSUMS = "SHA256SUMS"
METADATA_LIMIT = 1024 * 1024
ASSET_LIMIT = 8 * 1024**3


def positive(value: object) -> int:
    """Require a positive integer, excluding booleans."""
    if type(value) is not int or value <= 0:
        raise ValueError("Invalid publication ID or size")
    return value


def identity(plan: Record, run: int, correlation: str) -> Record:
    """Bind schema v1 to the exact publication, including custom tags."""
    return {
        **{key: plan[key] for key in ("repository", "version", "tag", "revision")},
        "schema_version": 1,
        "workflow": plan["publication"]["workflow"],
        "run_id": positive(run),
        "request_id": correlation,
    }


def declarations(plan: Record) -> dict[str, str]:
    """Require distinct safe identifiers and filenames including metadata."""
    declared = {
        name(row["id"], "artifact ID"): name(row["file"], "artifact file")
        for row in plan["artifacts"]
    }
    count = len(plan["artifacts"])
    files = [*declared.values(), CHECKSUMS, MANIFEST]
    if (
        not count
        or len({key.casefold() for key in declared}) != count
        or len({file.casefold() for file in files}) != count + 2
    ):
        raise ValueError("Empty or conflicting artifact declarations")
    return declared


def local_record(path: Path, identifier: str) -> Record:
    """Stream a single regular file and reject links and concurrent edits."""
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError("Unsafe artifact")
    if positive(before.st_size) > ASSET_LIMIT:
        raise ValueError("Oversized artifact")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError("Artifact replaced")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    after = path.lstat()
    if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
        raise ValueError("Artifact changed")
    return {"id": identifier, "file": path.name, "size": before.st_size, "sha256": digest}


def checksum_bytes(rows: list[Record]) -> bytes:
    """Preserve declaration order and GNU text-mode spacing."""
    return "".join(f"{r['sha256']}  {r['file']}\n" for r in rows).encode("ascii")


def generate(
    directory: Path, plan: Record, run: int, correlation: str, *, prepared: bool = False
) -> dict[str, bytes]:
    """Return deterministic metadata bytes for a closed payload directory."""
    version_tuple(plan["version"])
    branch(plan["tag"])
    workflow(plan["publication"]["workflow"])
    if (
        not valid_repository(plan["repository"])
        or not re.fullmatch("[a-f0-9]{40}", plan["revision"])
        or not re.fullmatch("[A-Za-z0-9_-]{1,128}", correlation)
    ):
        raise ValueError("Invalid release identity")
    declared = declarations(plan)
    expected = set(declared.values())
    if prepared:
        expected.update((CHECKSUMS, MANIFEST))
    if directory.is_symlink() or {p.name for p in directory.iterdir()} != expected:
        raise ValueError("Unexpected release inventory")
    rows = [local_record(directory / file, key) for key, file in declared.items()]
    manifest = dict(identity(plan, run, correlation), artifacts=rows)
    result = {
        CHECKSUMS: checksum_bytes(rows),
        MANIFEST: (json.dumps(manifest, sort_keys=True) + "\n").encode(),
    }
    if any(len(data) > METADATA_LIMIT for data in result.values()):
        raise ValueError("Oversized release metadata")
    return result


def package_checksums(directory: Path, revision: str) -> None:
    """Keep the legacy wheel-first package contract without inventing run evidence."""
    (wheel,) = directory.glob("forge_ci-*.whl")
    version = wheel.name.split("-")[1]
    version_tuple(version)
    if wheel.name != f"forge_ci-{version}-py3-none-any.whl" or not re.fullmatch(
        "[a-f0-9]{40}", revision
    ):
        raise ValueError("Invalid package candidate")
    rows = [
        local_record(directory / wheel.name, "wheel"),
        local_record(directory / "bootstrap_quality.sh", "bootstrap"),
    ]
    with (directory / CHECKSUMS).open("xb") as output:
        output.write(checksum_bytes(rows))


if __name__ == "__main__":
    package_checksums(Path(sys.argv[1]), sys.argv[2])
