"""Durable installation receipts and atomic per-user activation."""

import hashlib
import os
import shutil
import sqlite3
from contextlib import closing
from importlib.metadata import PackageNotFoundError, PathDistribution, version
from pathlib import Path

from forge_core.ecosystem import CHANNELS, Record, compatible, location


def tool_version() -> str:
    """Identify the executing distribution, including source checkouts."""
    try:
        return version("forge-ci")
    except PackageNotFoundError:
        import tomllib

        return str(
            tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"][
                "version"
            ]
        )


def database() -> sqlite3.Connection:
    """Keep installations and both activation pointers in one transaction domain."""
    base = location()
    base.mkdir(mode=0o700, exist_ok=True, parents=True)
    connection = sqlite3.connect(base / "platform.sqlite3", timeout=30)
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS runtime (
            version TEXT PRIMARY KEY, digest TEXT NOT NULL, directory TEXT UNIQUE NOT NULL,
            revision TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS integrity (
            version TEXT PRIMARY KEY, content TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS channel (
            name TEXT PRIMARY KEY, active TEXT NOT NULL, previous TEXT);
    """)
    return connection


def snapshot(*, readonly: bool = False) -> Record:
    """Read all pointers and receipts in a single SQLite snapshot."""
    if readonly:
        path = location() / "platform.sqlite3"
        if not path.is_file():
            return {"channels": {}, "versions": {}}
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
    else:
        connection = database()
    with closing(connection) as db:
        db.execute("BEGIN")
        return {
            "channels": {r["name"]: r["active"] for r in db.execute("SELECT * FROM channel")},
            "versions": {r["version"]: dict(r) for r in db.execute("SELECT * FROM runtime")},
        }


def resolve(state: Record, limits: Record) -> Record:
    """Exact overrides never cause an implicit downgrade or network request."""
    selected = limits.get("exact") or state["channels"].get(limits["channel"])
    if not selected or selected not in state["versions"]:
        raise ValueError("No installed platform for this channel or exact version")
    if not compatible(selected, limits):
        raise ValueError(f"Incompatible ForgeMetalWare {selected} for {limits}")
    return dict(state["versions"][selected])


def runtime_digest(directory: Path) -> str:
    """Detect changes to a stored runtime before reactivation."""
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if path.is_symlink() or path.is_file():
            digest.update(os.fsencode(path.relative_to(directory)) + b"\0")
            if path.is_symlink():
                digest.update(os.fsencode(os.readlink(path)))
            else:
                with path.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def activate(channel: str, selected: str | None = None, *, expected: str = "") -> str:
    """Serialize activation and rollback while retaining running environments."""
    if channel not in CHANNELS:
        raise ValueError("Unknown release channel")
    with closing(database()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT active,previous FROM channel WHERE name=?", (channel,)).fetchone()
        target = selected or (row["previous"] if row else None)
        receipt = db.execute("SELECT * FROM runtime WHERE version=?", (target,)).fetchone()
        if not receipt or not (Path(receipt["directory"]) / "bin/forge").is_file():
            raise ValueError("No usable runtime for activation")
        seal = db.execute("SELECT content FROM integrity WHERE version=?", (target,)).fetchone()
        if not seal or runtime_digest(Path(receipt["directory"])) != seal[0]:
            raise ValueError("Installed runtime integrity check failed")
        if expected and receipt["digest"] != expected:
            raise ValueError("Installed manifest mismatch")
        if not row or row["active"] != target:
            db.execute(
                "INSERT OR REPLACE INTO channel VALUES(?,?,?)",
                (channel, target, row["active"] if row else None),
            )
        return str(target)


def project_environment(root: Path, runtime: Path) -> Path:
    """Keep mutable quality dependencies out of the immutable platform."""
    key = hashlib.sha256(os.fsencode(root) + b"\0" + os.fsencode(runtime)).hexdigest()
    return location() / "projects" / key


def command_provenance(home: Path) -> Record:
    """Inspect PATH and owned launchers without executing any command."""
    local_bin = home / ".local/bin"
    managed = home / ".local/share/forge-ci/commands"
    runtime = home / ".local/share/forge-ci/runtime"
    host_version: str | None = None
    if runtime.is_dir() and not runtime.is_symlink():
        candidates = list(runtime.glob("lib/python*/site-packages/forge_ci-*.dist-info"))
        if len(candidates) == 1 and candidates[0].is_dir() and not candidates[0].is_symlink():
            try:
                host_version = PathDistribution(candidates[0]).version
            except (OSError, ValueError, TypeError):
                pass

    report: Record = {}
    for name in ("forge", "forge-ci", "forge-release"):
        found = shutil.which(name)
        public = local_bin / name
        pointer = managed / name
        item: Record = {"resolved": found, "kind": "missing"}
        if found is None:
            if public.exists() or public.is_symlink():
                item["kind"] = "not-on-path"
        elif Path(found).resolve() != public.resolve():
            item["kind"] = "path-shadowed"
        elif not (
            public.is_symlink()
            and Path(os.readlink(public)) == pointer
            and pointer.is_file()
            and not pointer.is_symlink()
        ):
            item["kind"] = "unmanaged"
        else:
            try:
                header = pointer.read_text(encoding="utf-8").splitlines()[:4]
            except (OSError, UnicodeError):
                header = []
            if len(header) >= 3 and header[1] == "# Forge CI managed command":
                if header[2] == "# ForgeMetalWare platform":
                    item["kind"] = "platform-dispatcher"
                else:
                    item["kind"] = "legacy-host-runtime"
                    item["host_version"] = host_version
                    item["warning"] = "Legacy launcher bypasses platform version selection"
            else:
                item["kind"] = "unrecognized-managed"
        report[name] = item
    return report


def diagnostics(root: Path) -> Record:
    """Report legacy files and shell commands masking the shared installation."""
    legacy = [
        p
        for p in (
            "ci/forge.lock",
            ".venv-quality/bin/forge-ci",
            ".venv/bin/forge-ci",
            "scripts/install_forge_ci.sh",
        )
        if (root / p).exists()
    ]
    shadowed = {}
    for name in ("forge", "forge-ci", "forge-release"):
        found = shutil.which(name)
        if found and Path(found).resolve() != (Path.home() / ".local/bin" / name).resolve():
            shadowed[name] = found
    return {
        "legacy": legacy,
        "shadowed": shadowed,
        "commands": command_provenance(Path.home()),
    }
