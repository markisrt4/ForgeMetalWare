"""Verify published onboarding release artifacts without executing them."""

import hashlib
import re
import subprocess
import tempfile
from pathlib import Path

from forge_release.registry import valid_repository


def verify_checksums(directory: Path, version: str) -> None:
    """Require one matching SHA256 entry for each expected release asset."""
    expected = {"bootstrap_quality.sh", f"forge_ci-{version}-py3-none-any.whl"}
    entries: dict[str, str] = {}
    for line in (directory / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9_.-]+)", line)
        if match is None:
            raise ValueError("Invalid release checksum manifest")
        digest, name = match.groups()
        if name in entries:
            raise ValueError("Duplicate release checksum entry")
        entries[name] = digest
    for name in sorted(expected):
        with (directory / name).open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if entries.get(name) != actual:
            raise ValueError(f"Release checksum mismatch: {name}")


def verify_release(distribution: str, version: str, *, manifest: str | None = None) -> None:
    """Download public release assets and verify integrity before provisioning."""
    if not valid_repository(distribution) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid release identity")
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
        if manifest is not None:
            digest = hashlib.sha256((directory / "SHA256SUMS").read_bytes()).hexdigest()
            if digest != manifest:
                raise ValueError("Release manifest differs from trusted digest")
        verify_checksums(directory, version)
