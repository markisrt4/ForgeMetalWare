"""Shared repository qualification receipt format and dependency selection."""

import hashlib
import json
import re
import sys
from pathlib import Path


def baseline_path(root: Path, prefix: Path) -> Path:
    """Identify the qualification receipt for a repository and interpreter."""
    key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()
    return prefix / f".forge-environment-{key}.sha256"


def normalize_extras(values: object) -> tuple[str, ...]:
    """Validate and canonicalize dependency extra names."""
    if not isinstance(values, list) or any(
        not isinstance(item, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", item)
        for item in values
    ):
        raise ValueError("Expected dependency names in [consumer] extras")
    return tuple(sorted(set(values)))


def provisioned_extras(root: Path) -> tuple[str, ...] | None:
    """Read the exact selection from a project receipt. Legacy receipts need refresh."""
    path = baseline_path(root, Path(sys.prefix))
    if path.is_symlink():
        raise ValueError(f"Unsafe qualification receipt: {path}")
    if not path.is_file():
        return None
    lines = path.read_text().splitlines()
    if len(lines) == 1:
        return None
    if len(lines) != 2:
        from forge_core.quality_environment import setup_action

        raise ValueError(f"Invalid qualification receipt. Run forge-ci {setup_action(root)}")
    values = json.loads(lines[1])
    return normalize_extras(values)
