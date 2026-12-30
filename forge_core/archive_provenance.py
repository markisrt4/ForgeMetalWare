# SPDX-License-Identifier: MIT
"""Shared archive provenance evidence."""

import re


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
