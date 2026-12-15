"""Reuse successful local Python stages for the same clean checkout."""

import hashlib
import json
import os
import platform
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from forge_ci.environment_health import fingerprint


class StageCache:
    def __init__(self, root: Path, environment: dict[str, str]) -> None:
        self.root = root.resolve()
        cache_home = Path(environment.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        checkout = hashlib.sha256(os.fsencode(self.root)).hexdigest()
        self.directory = cache_home / "forge-ci" / "results-v1" / checkout
        self.environment = environment

    def key(self, command: list[str], deadline: int) -> str | None:
        try:
            status = subprocess.check_output(
                [
                    "git",
                    "status",
                    "--porcelain",
                    "--untracked-files=all",
                    "--ignore-submodules=none",
                ],
                cwd=self.root,
                stderr=subprocess.DEVNULL,
            )
            if status:
                return None
            revision = (
                subprocess.check_output(
                    ["git", "rev-parse", "HEAD"],
                    cwd=self.root,
                    stderr=subprocess.DEVNULL,
                )
                .decode()
                .strip()
            )
            inputs = (
                revision,
                fingerprint(self.root),
                platform.platform(),
                platform.machine(),
                sorted(self.environment.items()),
                command,
                deadline,
            )
            return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
        except (OSError, ValueError, subprocess.CalledProcessError):
            return None

    def lookup(self, stage: str, key: str) -> str | None:
        try:
            record = json.loads((self.directory / f"{stage}.json").read_text())
            if isinstance(record, dict) and record.get("key") == key:
                stamp = record.get("completed_at")
                if isinstance(stamp, str):
                    return datetime.fromisoformat(stamp).isoformat()
        except (OSError, ValueError):
            pass
        return None

    def record(self, stage: str, key: str) -> None:
        temporary = None
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.directory, delete=False
            ) as stream:
                temporary = Path(stream.name)
                json.dump(
                    {"key": key, "completed_at": datetime.now(UTC).isoformat()},
                    stream,
                )
            temporary.replace(self.directory / f"{stage}.json")
        except OSError:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
