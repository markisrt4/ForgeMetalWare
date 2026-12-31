"""Verify published onboarding release artifacts without executing them."""

import hashlib
import re
import subprocess
import tempfile
from pathlib import Path

from forge_release.registry import valid_repository


def verify_checksums(directory: Path, version: str, *, manifest: str | None = None) -> None:
    """Require one matching SHA256 entry for each expected release asset."""
    expected = {"bootstrap_quality.sh", f"forge_ci-{version}-py3-none-any.whl"}
    entries: dict[str, str] = {}
    content = (directory / "SHA256SUMS").read_bytes()
    if manifest is not None and hashlib.sha256(content).hexdigest() != manifest:
        raise ValueError("Release manifest differs from trusted digest")
    for line in content.decode("utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9_.-]+)", line)
        if match is None:
            raise ValueError("Invalid release checksum manifest")
        digest, name = match.groups()
        if name in entries:
            raise ValueError("Duplicate release checksum entry")
        entries[name] = digest
    if set(entries) != expected:
        raise ValueError("Unexpected release checksum inventory")
    for name in sorted(expected):
        with (directory / name).open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if entries.get(name) != actual:
            raise ValueError(f"Release checksum mismatch: {name}")


def verify_release(
    distribution: str, version: str, *, manifest: str | None = None, offline: Path | None = None
) -> None:
    """Download public release assets and verify integrity before provisioning."""
    if not valid_repository(distribution) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid release identity")
    if offline is not None:
        if not manifest or not re.fullmatch("[a-f0-9]{64}", manifest):
            raise ValueError("Offline verification requires a trusted release manifest")
        directory = offline.absolute()
        if directory.resolve() != directory or not directory.is_dir():
            raise ValueError("Unsafe offline release directory")
        for name in ("SHA256SUMS", "bootstrap_quality.sh", f"forge_ci-{version}-py3-none-any.whl"):
            asset = directory / name
            if asset.is_symlink() or not asset.is_file():
                raise ValueError(f"Unsafe or missing release asset: {name}")
        verify_checksums(directory, version, manifest=manifest)
        return
    with tempfile.TemporaryDirectory(prefix="forge-release-") as work:
        directory = Path(work)
        for name in (
            "SHA256SUMS",
            "bootstrap_quality.sh",
            f"forge_ci-{version}-py3-none-any.whl",
        ):
            url = f"https://github.com/{distribution}/releases/download/v{version}/{name}"
            subprocess.run(
                [
                    "curl",
                    "--disable",
                    "--fail",
                    "--silent",
                    "--show-error",
                    "--location",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "--connect-timeout",
                    "15",
                    "--max-time",
                    "120",
                    "--max-filesize",
                    "104857600",
                    "--output",
                    str(directory / name),
                    url,
                ],
                check=True,
                timeout=130,
            )
        verify_checksums(directory, version, manifest=manifest)


def published_pin(distribution: str, version: str | None) -> tuple[str, str]:
    """Read the provider's independent SHA256SUMS digest for an exact stable inventory."""
    from forge_release.cli import version_tuple
    from forge_release.provider import request

    if not valid_repository(distribution):
        raise ValueError("Invalid distribution repository")
    if version is not None:
        version_tuple(version)
    endpoint = "latest" if version is None else "tags/v" + version
    release = request(f"repos/{distribution}/releases/{endpoint}")
    tag = release.get("tag_name")
    if (
        not isinstance(tag, str)
        or not tag.startswith("v")
        or release.get("draft") is not False
        or release.get("prerelease") is not False
        or not release.get("published_at")
        or (version is not None and tag != "v" + version)
    ):
        raise ValueError("Expected a published stable distribution tag")
    number = tag[1:]
    version_tuple(number)
    expected = {"bootstrap_quality.sh", f"forge_ci-{number}-py3-none-any.whl", "SHA256SUMS"}
    assets = release.get("assets")
    if not isinstance(assets, list) or len(assets) != len(expected):
        raise ValueError("Unexpected release asset inventory")
    digests = {}
    for row in assets:
        if (
            not isinstance(row, dict)
            or row.get("name") not in expected
            or row.get("state") != "uploaded"
        ):
            raise ValueError("Invalid or duplicate release asset")
        expected.remove(row["name"])
        digest = row.get("digest")
        if not isinstance(digest, str) or not re.fullmatch("sha256:[0-9a-f]{64}", digest):
            raise ValueError("Missing independent provider digest. Supply --manifest-sha256")
        digests[row["name"]] = digest[7:]
    return number, digests["SHA256SUMS"]
