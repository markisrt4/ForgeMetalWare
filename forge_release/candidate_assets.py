"""Bind a closed candidate bundle to an authenticated producer gate."""

import hashlib
import io
import json
import re
import shutil
import stat
import zipfile
from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.artifact_metadata import (
    CHECKSUMS,
    MANIFEST,
    declarations,
    generate,
    local_record,
    positive,
)
from forge_release.evidence import fingerprint
from forge_release.materialization import install, staging
from forge_release.operations import gate
from forge_release.provider import GitHub


def candidate_archive(provider: GitHub, plan: Record, number: int) -> Record:
    """Reject reruns, foreign repositories and missing or ambiguous archives."""
    spec = plan["consumer_qualification"]
    workflow = spec["workflow"]
    row = gate(
        provider, positive(number), plan["repository"], plan["revision"], plan["source"], workflow
    )
    if (
        positive(row["workflow_id"]) != plan["workflows"][workflow]["id"]
        or positive(row["run_attempt"]) != 1
        or any(
            positive(row[k]["id"]) != plan["repository_id"]
            or positive(row[k]["owner"]["id"]) != plan["owner_id"]
            for k in ("repository", "head_repository")
        )
    ):
        raise ValueError("Candidate run identity mismatch")
    matches = [a for a in provider.artifacts(number) if a["name"] == spec["artifact"]]
    if len(matches) != 1:
        raise ValueError("Expected one candidate archive")
    item = matches[0]
    if (
        item["expired"] is not False
        or positive(item["size_in_bytes"]) > 100_000_000
        or not re.fullmatch("sha256:[0-9a-f]{64}", item["digest"])
        or positive(item["workflow_run"]["id"]) != number
    ):
        raise ValueError("Unverifiable candidate archive")
    return dict(
        id=positive(item["id"]),
        run_id=number,
        digest=item["digest"],
        size_in_bytes=item["size_in_bytes"],
        expired=False,
    )


def unpack(body: bytes, directory: Path, plan: Record) -> None:
    """Write only declared, flat, regular payloads. Never extract archive paths."""
    expected = set(declarations(plan).values())
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        members = archive.infolist()
        if (
            len(members) != len(expected)
            or {m.orig_filename for m in members} != expected
            or sum(m.file_size for m in members) > 512_000_000
        ):
            raise ValueError("Unexpected candidate inventory")
        for member in members:
            if (
                member.filename != member.orig_filename
                or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG)
                or member.flag_bits & 1
            ):
                raise ValueError("Unsafe candidate member")
            with archive.open(member) as source, (directory / member.filename).open("xb") as target:
                shutil.copyfileobj(source, target)


def materialize(provider: GitHub, plan: Record, destination: Path) -> Record:
    """Verify the provider digest and install a private local verification receipt."""
    archive = plan["candidate_archive"]
    run = archive["run_id"]
    if candidate_archive(provider, plan, run) != archive:
        raise ValueError("Candidate archive changed after approval")
    body = provider.download(archive)
    if (
        len(body) != archive["size_in_bytes"]
        or "sha256:" + hashlib.sha256(body).hexdigest() != archive["digest"]
    ):
        raise ValueError("Candidate digest mismatch")
    with staging(destination) as stage:
        if stage is None:
            raise ValueError("Missing candidate staging directory")
        try:
            unpack(body, stage, plan)
        except zipfile.BadZipFile as exc:
            raise ValueError("Invalid candidate archive") from exc
        origin = dict(plan, publication=plan["consumer_qualification"])
        metadata = generate(stage, origin, run, str(archive["id"]))
        for file, data in metadata.items():
            (stage / file).write_bytes(data)
        assets = json.loads(metadata[MANIFEST])["artifacts"]
        verified = dict(
            assets=assets,
            digest=fingerprint(assets),
            provenance=local_record(stage / MANIFEST, "provenance"),
            checksums=local_record(stage / CHECKSUMS, "checksums"),
        )
        install(stage, destination, verified)
    return verified
