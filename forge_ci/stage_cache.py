"""Reuse successful local Python stages for the same content snapshot."""

import hashlib
import json
import os
import platform
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from forge_ci.environment_health import fingerprint
from forge_ci_engine.inputs import snapshot


class StageCache:
    def __init__(self, root: Path, environment: dict[str, str]) -> None:
        self.root = root.resolve()
        cache_home = Path(environment.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        checkout = hashlib.sha256(os.fsencode(self.root)).hexdigest()
        self.directory = cache_home / "forge-ci" / "results-v2" / checkout
        self.environment = environment

    def key(self, command: list[str], deadline: int) -> str | None:
        try:
            revision = snapshot(self.root)
            engine = hashlib.sha256()
            for package in ("forge_core", "forge_ci", "forge_ci_engine"):
                for path in sorted(
                    (Path(__file__).resolve().parents[1] / package).glob("*.py")
                ):
                    engine.update(
                        path.name.encode() + hashlib.sha256(path.read_bytes()).digest()
                    )
            inputs = (
                revision,
                fingerprint(self.root),
                platform.platform(),
                platform.machine(),
                engine.hexdigest(),
                sorted(
                    (k, v)
                    for k, v in self.environment.items()
                    if k
                    not in {
                        "SSH_AUTH_SOCK",
                        "SSH_AGENT_PID",
                        "SSH_CLIENT",
                        "SSH_CONNECTION",
                        "SSH_TTY",
                    }
                ),
                command,
                deadline,
            )
            return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
        except (OSError, ValueError, subprocess.CalledProcessError):
            return None

    def lookup(self, stage: str, key: str) -> str | None:
        try:
            record = json.loads((self.directory / f"{stage}-{key}.json").read_text())
            if isinstance(record, dict) and record.get("key") == key:
                stamp = record.get("completed_at")
                if isinstance(stamp, str):
                    when = datetime.fromisoformat(stamp)
                    if (
                        when.tzinfo
                        and 0 <= (datetime.now(UTC) - when).total_seconds() < 7 * 86400
                    ):
                        return when.isoformat()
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
            temporary.replace(self.directory / f"{stage}-{key}.json")
            for old in sorted(
                self.directory.glob("*.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[128:]:
                old.unlink(missing_ok=True)
        except OSError:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
