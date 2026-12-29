"""Reuse successful local Python stages for the same content snapshot."""

import hashlib
import json
import os
import platform
import subprocess
import sysconfig
import tempfile
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from urllib.parse import unquote, urlparse

from forge_ci_engine.environment import fingerprint
from forge_ci_engine.inputs import snapshot
from forge_core.qualification import provisioned_extras

# Shell bookkeeping changes between prompts. Preserve unknown variables,
# including application settings, tool options, paths and locale.
SESSION_FIELDS = frozenset(
    {
        "SSH_AUTH_SOCK",
        "SSH_AGENT_PID",
        "SSH_CLIENT",
        "SSH_CONNECTION",
        "SSH_TTY",
        "_",
        "SHLVL",
        "OLDPWD",
        "HISTCMD",
        "PS1",
        "PS2",
        "PROMPT_COMMAND",
        "STARSHIP_DURATION",
        "STARSHIP_SESSION_KEY",
        "STARSHIP_PIPE_STATUS",
        "STARSHIP_CMD_STATUS",
        "STARSHIP_START_TIME",
        "STARSHIP_SHELL",
        "TERM_SESSION_ID",
        "WINDOWID",
    }
)


def digest(value: object) -> str:
    """Hash canonical JSON without persisting input values."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def editable_inputs(root: Path) -> dict[str, str]:
    """Installed version metadata alone cannot identify an editable checkout."""
    revisions = {}
    for package in metadata.distributions():
        origin = json.loads(package.read_text("direct_url.json") or "{}")
        if not origin.get("dir_info", {}).get("editable"):
            continue
        url = urlparse(origin["url"])
        if url.scheme != "file" or url.netloc:
            raise ValueError("Unknown editable source")
        path = Path(unquote(url.path)).resolve()
        if path != root and str(path) not in revisions:
            head = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=path, stderr=subprocess.DEVNULL
            )
            revisions[str(path)] = head.decode().strip() + snapshot(path, {})
    return revisions


class StageCache:
    def __init__(self, root: Path, environment: dict[str, str]) -> None:
        self.root = root.resolve()
        cache_home = Path(environment.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        checkout = hashlib.sha256(os.fsencode(self.root)).hexdigest()
        self.directory = cache_home / "forge-ci" / "results-v2" / checkout
        self.environment = environment
        self.parts: dict[str, str] = {}
        self.current_key: str | None = None

    def key(
        self, command: list[str], deadline: int, *, entries: dict[str, str] | None = None
    ) -> str | None:
        self.parts = {}
        self.current_key = None
        try:
            if entries is None:
                revision = snapshot(self.root)
            else:
                entries.clear()
                revision = snapshot(self.root, entries)
            engine = hashlib.sha256()
            engine_root = Path(__file__).resolve().parents[1]
            for package in (
                "forge_core",
                "forge_ci",
                "forge_ci_engine",
                "forge_release",
                "forge_audit",
                "forge_design",
            ):
                for path in sorted((engine_root / package).glob("*.py")):
                    # Only reuse bytes hashed during this exact snapshot pass.
                    record = None
                    if entries is not None and engine_root == self.root:
                        record = entries.get(path.relative_to(self.root).as_posix())
                    content = (
                        bytes.fromhex(record.partition(":")[2])[4:]
                        if record
                        else hashlib.sha256(path.read_bytes()).digest()
                    )
                    engine.update(path.name.encode() + content)
            self.parts = {
                "files": revision,
                "dependencies/config": fingerprint(self.root),
                "project selection": digest(provisioned_extras(self.root)),
                "platform": digest(
                    [
                        platform.platform(),
                        platform.machine(),
                        sysconfig.get_config_var("SOABI"),
                        platform.libc_ver(),
                    ]
                ),
                "engine": engine.hexdigest(),
                "environment": digest(
                    {k: v for k, v in self.environment.items() if k not in SESSION_FIELDS}
                ),
                "command/timeout": digest([command, deadline]),
            }
            if entries is not None:
                self.parts["editable"] = digest(editable_inputs(self.root))
            self.current_key = digest(self.parts)
            return self.current_key
        except (OSError, ValueError, subprocess.CalledProcessError):
            return None

    def explain(self, stage: str) -> str:
        """Compare categories against the most recent local success."""
        if not self.current_key:
            return "snapshot unavailable"
        try:
            previous = max(
                self.directory.glob(f"{stage}-*.json"),
                key=lambda p: p.stat().st_mtime_ns,
                default=None,
            )
            if previous is None:
                return "no stored success"
            record = json.loads(previous.read_text())
            if not isinstance(record, dict) or not isinstance(record.get("parts"), dict):
                return "prior record lacks input details"
            changes = [
                name for name, value in self.parts.items() if record["parts"].get(name) != value
            ]
            return "changed: " + ", ".join(changes) if changes else "record expired or invalid"
        except (OSError, ValueError, OverflowError, RecursionError):
            return "prior evidence unreadable"

    def lookup(self, stage: str, key: str) -> str | None:
        try:
            record = json.loads((self.directory / f"{stage}-{key}.json").read_text())
            if (
                isinstance(record, dict)
                and record.get("key") == key
                and record.get("schema") == 2
                and record.get("stage") == stage
                and record.get("outcome") == "PASS"
                and digest(record.get("parts")) == key
            ):
                stamp = record.get("completed_at")
                if isinstance(stamp, str):
                    when = datetime.fromisoformat(stamp)
                    if when.tzinfo and 0 <= (datetime.now(UTC) - when).total_seconds() < 7 * 86400:
                        return when.isoformat()
        except (OSError, ValueError, OverflowError, RecursionError):
            pass
        return None

    def record(self, stage: str, key: str) -> bool:
        if self.current_key != key:
            return False
        temporary = None
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.directory, delete=False
            ) as stream:
                temporary = Path(stream.name)
                json.dump(
                    {
                        "schema": 2,
                        "stage": stage,
                        "outcome": "PASS",
                        "key": key,
                        "parts": self.parts,
                        "completed_at": datetime.now(UTC).isoformat(),
                    },
                    stream,
                )
            temporary.replace(self.directory / f"{stage}-{key}.json")
        except OSError:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            return False
        try:
            for old in sorted(
                self.directory.glob("*.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[128:]:
                old.unlink(missing_ok=True)
        except OSError:
            pass
        return True


__all__ = ["SESSION_FIELDS", "StageCache", "digest", "fingerprint", "snapshot"]
