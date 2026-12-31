"""Stream immutable release assets and verify publication-run provenance."""

import hashlib
import io
import json
import os
import re
import selectors
import subprocess
import time
import zipfile
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote

from forge_core.ecosystem import Record
from forge_release.artifact_metadata import (
    ASSET_LIMIT,
    CHECKSUMS,
    MANIFEST,
    METADATA_LIMIT,
    declarations,
    identity,
)
from forge_release.artifact_metadata import positive as positive
from forge_release.contracts import name
from forge_release.provider import GitHub, pages, request

DIGEST = r"[0-9a-f]{64}"


def tag_commit(provider: GitHub, tag: str) -> str:
    """Peel bounded annotated tag chains without resolving ambiguous short refs."""
    ref = request(f"{provider.base}/git/ref/tags/{quote(tag, safe='/')}")
    if ref["ref"] != "refs/tags/" + tag:
        raise ValueError("Unexpected release tag")
    obj = ref["object"]
    for _ in range(10):
        sha = str(obj["sha"])
        if not re.fullmatch("[a-f0-9]{40}", sha):
            break
        if obj["type"] == "commit":
            return sha
        if obj["type"] != "tag":
            break
        annotated = request(f"{provider.base}/git/tags/{sha}")
        if annotated["sha"] != sha:
            break
        obj = annotated["object"]
    raise ValueError("Invalid or excessively nested release tag")


def inventory(provider: GitHub, plan: Record) -> tuple[int, dict[str, Record]]:
    """Require one published release with a closed, unambiguous asset set."""
    if tag_commit(provider, plan["tag"]) != plan["revision"]:
        raise ValueError("Release tag differs from approved revision")
    matches = [r for r in provider.releases() if r["tag_name"] == plan["tag"]]
    if (
        len(matches) != 1
        or matches[0]["draft"] is not False
        or not matches[0]["published_at"]
        or matches[0]["prerelease"] is not False
    ):
        raise ValueError("Expected one complete stable release")
    number = positive(matches[0]["id"])
    return number, asset_inventory(provider, plan, number)


def asset_inventory(provider: GitHub, plan: Record, number: int) -> dict[str, Record]:
    """Check a complete draft or published inventory by immutable release ID."""
    assets: dict[str, Record] = {}
    ids: set[int] = set()
    for row in pages(f"{provider.base}/releases/{number}/assets"):
        filename = name(row["name"], "release asset")
        ident = positive(row["id"])
        size = positive(row["size"])
        if row["state"] != "uploaded" or filename in assets or ident in ids or size > ASSET_LIMIT:
            raise ValueError("Duplicate, incomplete or oversized release asset")
        ids.add(ident)
        assets[filename] = {
            "id": ident,
            "size": size,
            "name": filename,
            "digest": row.get("digest"),
        }
    expected = set(declarations(plan).values()) | {MANIFEST, CHECKSUMS}
    if set(assets) != expected:
        raise ValueError("Missing or unexpected release assets")
    return assets


def stream_asset(
    provider: GitHub, asset: Record, *, metadata: bool = False, sink: BinaryIO | None = None
) -> tuple[str, bytes]:
    """Hash a bounded gh response, retaining only small metadata in memory."""
    size = positive(asset["size"])
    if size > (METADATA_LIMIT if metadata else ASSET_LIMIT):
        raise ValueError("Release asset exceeds download limit")
    endpoint = f"{provider.base}/releases/assets/{positive(asset['id'])}"
    digest = hashlib.sha256()
    body = bytearray()
    received = 0
    deadline = time.monotonic() + 1800
    with subprocess.Popen(
        [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "-H",
            "Accept: application/octet-stream",
            endpoint,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    ) as proc:
        try:
            if proc.stdout is None:
                raise OSError("Missing asset stream")
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(min(90, remaining)):
                        raise OSError("Release asset download timed out")
                    chunk = os.read(proc.stdout.fileno(), 128 * 1024)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > size:
                        raise ValueError("Excess release asset bytes")
                    digest.update(chunk)
                    if sink is not None:
                        sink.write(chunk)
                    if metadata:
                        body.extend(chunk)
            if proc.wait(timeout=10) or received != size:
                raise ValueError("Incomplete release asset download")
        finally:
            if proc.poll() is None:
                proc.kill()
    result = digest.hexdigest()
    if asset.get("digest") not in (None, "sha256:" + result):
        raise ValueError("Provider asset digest mismatch")
    return result, bytes(body)


def checksums(data: bytes, expected: set[str]) -> dict[str, str]:
    """Parse an exact GNU SHA256SUMS inventory."""
    values: dict[str, str] = {}
    for line in data.decode("ascii").removesuffix("\n").split("\n"):
        match = re.fullmatch(f"({DIGEST}) [ *](.+)", line)
        if not match:
            raise ValueError("Malformed checksum entry")
        file = name(match[2], "checksum filename")
        if file in values or file not in expected:
            raise ValueError("Duplicate or unexpected checksum")
        values[file] = match[1]
    if set(values) != expected:
        raise ValueError("Incomplete checksums")
    return values


def unique_fields(pairs: list[tuple[str, object]]) -> Record:
    """Reject duplicate JSON fields at every depth."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate provenance field")
    return result


def anchored(provider: GitHub, run: int, correlation: str, body: bytes) -> int:
    """Compare release metadata to the provider-digested Actions archive for this run."""
    artifacts = [
        a for a in provider.artifacts(run) if a["name"] == "forge-provenance-" + correlation
    ]
    if len(artifacts) != 1:
        raise ValueError("Expected unique publication run provenance")
    artifact = artifacts[0]
    source = artifact.get("workflow_run")
    if (
        (source is not None and (not isinstance(source, dict) or source.get("id") != run))
        or artifact.get("expired") is not False
        or positive(artifact["size_in_bytes"]) > 2 * METADATA_LIMIT
    ):
        raise ValueError("Unexpected provenance archive")
    archive = provider.download(artifact)
    if (
        len(archive) != artifact["size_in_bytes"]
        or "sha256:" + hashlib.sha256(archive).hexdigest() != artifact["digest"]
    ):
        raise ValueError("Untrusted provenance archive")
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        if bundle.namelist() != [MANIFEST]:
            raise ValueError("Unexpected provenance archive contents")
        member = bundle.getinfo(MANIFEST)
        if (
            member.file_size != len(body)
            or member.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
            or member.flag_bits & 1
            or bundle.read(member) != body
        ):
            raise ValueError("Release provenance differs from run evidence")
    return positive(artifact["id"])


def verify_assets(
    provider: GitHub,
    plan: Record,
    run: int,
    correlation: str,
    *,
    stage: Path | None = None,
) -> Record:
    """Verify arbitrary product bytes without extracting or executing product files."""
    release, assets = inventory(provider, plan)

    def fetch(filename: str, *, metadata: bool = False) -> tuple[str, bytes]:
        asset = assets[filename]
        if stage is None:
            return stream_asset(provider, asset, metadata=metadata)
        with (stage / name(filename, "asset")).open("xb") as sink:
            result = stream_asset(provider, asset, metadata=metadata, sink=sink)
            sink.flush()
            os.fsync(sink.fileno())
            return result

    manifest_digest, body = fetch(MANIFEST, metadata=True)
    anchor = anchored(provider, run, correlation, body)
    data = json.loads(body.decode("utf-8"), object_pairs_hook=unique_fields)
    expected = identity(plan, run, correlation)
    if (
        not isinstance(data, dict)
        or set(data) != set(expected) | {"artifacts"}
        or any(type(data[k]) is not type(v) or data[k] != v for k, v in expected.items())
    ):
        raise ValueError("Provenance identity mismatch")
    declared = declarations(plan)
    entries = data["artifacts"]
    if not isinstance(entries, list) or len(entries) != len(declared):
        raise ValueError("Incomplete artifact provenance")
    sums_digest, raw = fetch(CHECKSUMS, metadata=True)
    sums = checksums(raw, set(declared.values()))
    verified = []
    for item in entries:
        if (
            not isinstance(item, dict)
            or set(item) != {"id", "file", "size", "sha256"}
            or item["id"] not in declared
            or declared.pop(item["id"]) != item["file"]
        ):
            raise ValueError("Artifact identity mismatch")
        asset = assets[item["file"]]
        if (
            positive(item["size"]) != asset["size"]
            or sums[item["file"]] != item["sha256"]
            or fetch(item["file"])[0] != item["sha256"]
        ):
            raise ValueError("Artifact digest or size mismatch")
        verified.append(dict(item, asset_id=asset["id"]))
    if inventory(provider, plan) != (release, assets):
        raise ValueError("Release changed during verification")
    return {
        "release_id": release,
        "tag_revision": plan["revision"],
        "assets": verified,
        "provenance": {
            "verified": True,
            "sha256": manifest_digest,
            "file": MANIFEST,
            "asset_id": assets[MANIFEST]["id"],
            "size": len(body),
            "evidence_id": anchor,
        },
        "checksums": {
            "file": CHECKSUMS,
            "asset_id": assets[CHECKSUMS]["id"],
            "size": len(raw),
            "sha256": sums_digest,
        },
    }
