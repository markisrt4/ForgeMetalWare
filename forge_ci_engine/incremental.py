"""Keep pytest-testmon data provisional until Forge observes a complete success."""

from __future__ import annotations

import fcntl
import hashlib
import json
import shutil
import sqlite3
import subprocess
import tempfile
import time
import uuid
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing, contextmanager
from importlib import metadata
from pathlib import Path
from typing import Any

from forge_ci_engine.stage_cache import StageCache, digest

VERSION = "2.4.2"
MANIFEST = "pytest-incremental.json"
DATABASE = "pytest-testmon.db"
ERRORS = (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError)


def available() -> bool:
    """Limit the adapter to the evaluated selector and database API."""
    try:
        return metadata.version("pytest-testmon") == VERSION
    except metadata.PackageNotFoundError:
        return False


@contextmanager
def locked(directory: Path) -> Iterator[None]:
    """Serialize short publication transactions, never hold a lock during pytest."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "pytest.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def reset(directory: Path) -> None:
    """Invalidate active writers as well as committed test evidence."""
    with locked(directory):
        for name in (MANIFEST, DATABASE, "pytest.owner"):
            (directory / name).unlink(missing_ok=True)
        for entry in directory.glob("pytest-*.json"):
            entry.unlink(missing_ok=True)


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def known_sources(database: Path) -> set[str]:
    """Do not infer dependencies for files absent from testmon coverage."""
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        return {
            row[0]
            for row in db.execute("SELECT DISTINCT path FROM file JOIN fp ON file.id=fp.file_id")
        }


class PytestRun:
    """One private testmon database and the corresponding Forge input snapshot."""

    def __init__(self, cache: StageCache, events: Path, command: list[str], deadline: int) -> None:
        self.cache = cache
        self.directory = cache.directory
        self.command = command.copy()
        self.deadline = deadline
        self.events = events
        self.plan = events.with_name("selection.json")
        self.db = events.with_name("testmon.db")
        self.owner = uuid.uuid4().hex
        self.files: dict[str, str] = {}
        self.context = ""
        self.key: str | None = None
        self.reason = "fresh run"
        self.overhead = 0.0
        self.statistics: dict[str, object] = {}
        self.previous = 0

    def restore(self, previous: dict[str, Any]) -> tuple[list[str], list[str]]:
        """Allow incremental edits only to covered Python files with stable paths."""
        if not previous:
            self.reason = "no completed evidence"
            return [], []
        if previous["context"] != self.context or not 0 <= time.time() - previous["time"] < 604800:
            self.reason = "environment, dependencies, configuration, command or expiry"
            return [], []
        old = previous["files"]
        changed = sorted(
            name for name in self.files.keys() | old.keys() if self.files.get(name) != old.get(name)
        )
        if any(
            not old.get(name, "").startswith("py:")
            or not self.files.get(name, "").startswith("py:")
            or old[name][:11] != self.files[name][:11]
            for name in changed
        ):
            self.reason = "shared inputs, fixtures, native code or file set changed"
            return [], []
        database = self.directory / DATABASE
        if database.is_symlink() or checksum(database) != previous["database"]:
            raise ValueError("untrusted database")
        if changed and not set(changed) <= known_sources(database):
            self.reason = "unknown source dependencies"
            return [], []
        shutil.copyfile(database, self.db)
        self.reason = "testmon dependency selection"
        return previous["passed"], changed

    def prepare(
        self, command: list[str], env: dict[str, str], enabled: bool, always: list[str]
    ) -> None:
        """Withdraw prior evidence before launch, including bypass and partial runs."""
        start = time.monotonic()
        env.pop("FORGE_TESTMON_PLAN", None)
        installed = available() and not env.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD")
        try:
            with locked(self.directory):
                owner = self.directory / "pytest.owner"
                owner.write_text(self.owner)
                manifest = self.directory / MANIFEST
                previous = {}
                try:
                    if manifest.is_file() and not manifest.is_symlink():
                        previous = json.loads(manifest.read_text())
                        if previous.pop("seal") != digest(previous):
                            raise ValueError("untrusted evidence")
                        self.previous = int(previous["count"])
                finally:
                    manifest.unlink(missing_ok=True)
                if enabled and installed:
                    self.key = self.cache.key(self.command, self.deadline, entries=self.files)
                    if self.key:
                        self.context = digest(
                            {k: v for k, v in self.cache.parts.items() if k != "files"}
                        )
                        passed, changed = self.restore(previous)
                        self.plan.write_text(
                            json.dumps({"passed": passed, "changed": changed, "always": always})
                        )
                        env["FORGE_TESTMON_PLAN"] = str(self.plan)
                        env["TESTMON_DATAFILE"] = str(self.db)
                        command.insert(3, "--testmon")
                        return
                    self.reason = "unsafe inputs"
                elif enabled:
                    self.reason = "pytest-testmon unavailable or autoload disabled"
        except ERRORS + (AttributeError,):
            self.reason = "cache unavailable or invalid"
            self.key = None
        finally:
            self.overhead = time.monotonic() - start
        if installed:
            command.insert(3, "--no-testmon")
        else:
            command[3:3] = ["-p", "no:pytest-testmon"]

    def save(self, passed: set[str], count: int) -> bool:
        """Seal only a stable database after a matching before/after snapshot."""
        if self.cache.key(self.command, self.deadline, entries={}) != self.key:
            return False
        with locked(self.directory):
            if (self.directory / "pytest.owner").read_text() != self.owner:
                return False
            with tempfile.TemporaryDirectory(dir=self.directory) as staging:
                target = Path(staging) / DATABASE
                with (
                    closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True)) as source,
                    closing(sqlite3.connect(target)) as dest,
                ):
                    source.backup(dest)
                evidence = {
                    "context": self.context,
                    "files": self.files,
                    "passed": sorted(passed),
                    "count": count,
                    "time": time.time(),
                    "database": checksum(target),
                }
                manifest = Path(staging) / MANIFEST
                manifest.write_text(json.dumps(dict(evidence, seal=digest(evidence))))
                target.replace(self.directory / DATABASE)
                manifest.replace(self.directory / MANIFEST)
        return True

    def finish(self, success: bool, elapsed: float) -> str:
        """Require complete, consistent collection and setup-to-teardown receipts."""
        start = time.monotonic()
        events: dict[str, set[str]] = defaultdict(set)
        reused: set[str] = set()
        saved = False
        try:
            if self.events.exists():
                for line in self.events.read_text().splitlines():
                    kind, value = json.loads(line)
                    events[kind].add(value)
            workers = [
                json.loads(p.read_text()) for p in self.plan.parent.glob("selection.*.selection")
            ]
            if self.key and workers and all(worker == workers[0] for worker in workers):
                collected = workers[0]["collected"]
                reused = set(workers[0]["reused"])
                executed = events["start"]
                if (
                    success
                    and collected
                    and len(collected) == len(set(collected))
                    and not self.plan.with_suffix(".crash").exists()
                    and not events["fail"]
                    and events["complete"]
                    and events["complete"] <= {"0", "5"}
                    and executed == events["finish"] == (events["pass"] | events["skip"])
                    and not reused & executed
                    and set(collected) == reused | executed
                ):
                    saved = self.save((executed | reused) - events["skip"], len(collected))
        except ERRORS:
            self.reason = "incomplete or unavailable evidence"
        overhead = self.overhead + time.monotonic() - start
        self.statistics = {
            "stage": "pytest",
            "executed": len(events["start"]),
            "reused": len(reused),
            "invalidated": max(0, self.previous - len(reused)),
            "reason": self.reason,
            "cache_seconds": overhead,
            "saved": saved,
        }
        failures = {name.rsplit(" (", 1)[0] for name in events["fail"]}
        return (
            f"Pytest: executed={len(events['start'])} reused={len(reused)} "
            f"failed={len(failures)} skipped={len(events['skip'])} "
            f"invalidated={max(0, self.previous - len(reused))} cache={overhead:.3f}s "
            f"elapsed={elapsed:.3f}s ({self.reason}, evidence={'saved' if saved else 'not saved'})"
        )
