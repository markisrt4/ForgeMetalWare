# SPDX-License-Identifier: MIT
"""Normalize dependency source URLs for provenance comparison."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit


def git_source(url: str, *, declaration: bool = False) -> str:
    """Compare SSH and HTTPS Git transport without exposing user information."""
    if not declaration and (scp := re.fullmatch(r"(?:[^@/:]+@)?([A-Za-z0-9.-]+):([^/].*)", url)):
        url = f"ssh://{scp[1]}/{scp[2]}"
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"https", "ssh"}
        or not parsed.hostname
        or not parsed.path.strip("/")
        or (
            declaration
            and (
                parsed.password is not None
                or (
                    parsed.username is not None
                    and (parsed.scheme == "https" or parsed.username != "git")
                )
            )
        )
        or (declaration and (parsed.query or parsed.fragment))
    ):
        raise ValueError("Invalid Git repository URL")
    port = parsed.port
    default = 443 if parsed.scheme == "https" else 22
    host = parsed.hostname if port in {None, default} else f"{parsed.hostname}:{port}"
    return f"{host}{parsed.path.rstrip('/').removesuffix('.git')}"


def local_path(url: str) -> Path:
    """Resolve a local file URL without accepting a remote filesystem."""
    parsed = urlsplit(url)
    path = Path(unquote(parsed.path))
    if (
        parsed.scheme != "file"
        or parsed.netloc not in {"", "localhost"}
        or not path.is_absolute()
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Invalid local package URL")
    return path.resolve()


def wheel_source(url: str) -> tuple[str, str]:
    """Require a credential-free HTTPS wheel URL and an exact SHA-256 pin."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or not parsed.path.endswith(".whl")
        or not re.fullmatch(r"sha256=[0-9a-fA-F]{64}", parsed.fragment)
    ):
        raise ValueError("Expected HTTPS wheel URL with SHA-256 pin")
    return urlunsplit(parsed._replace(fragment="")), parsed.fragment[7:].lower()


def archive_digest(info: object) -> str:
    """Read consistent SHA-256 evidence from PEP 610 archive metadata."""
    if not isinstance(info, dict):
        return ""
    hashes = info.get("hashes", {})
    if not isinstance(hashes, dict):
        return ""
    digest = hashes.get("sha256")
    legacy = info.get("hash")
    if legacy is not None:
        if not isinstance(legacy, str):
            return ""
        if legacy.startswith("sha256="):
            if digest is not None and digest != legacy[7:]:
                return ""
            digest = legacy[7:]
    if isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        return digest.lower()
    return ""
