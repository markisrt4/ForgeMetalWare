"""Persist release observations, reservations and immutable local validation records."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from forge_core.ecosystem import Record, location
from forge_core.platform import tool_version


def database() -> sqlite3.Connection:
    """Share durable execution storage across checkouts and restarts."""
    base = location()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = base / "release.sqlite3"
    if path.is_symlink():
        raise ValueError("Unsafe release state")
    db = sqlite3.connect(path, timeout=10)
    os.chmod(path, 0o600)
    db.execute("CREATE TABLE IF NOT EXISTS operations (token TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS observations (kind TEXT, scope TEXT, body TEXT)")
    return db


def reserve(token: str) -> None:
    """Prevent repeated non-idempotent control actions across concurrent sessions."""
    with closing(database()) as db, db:
        if not db.execute("INSERT OR IGNORE INTO operations VALUES(?)", (token,)).rowcount:
            raise ValueError("Operation already requested. Inspect current status")


def record(kind: str, scope: str, data: Record) -> None:
    """Append observations without overwriting failures."""
    body = dict(data, observed=time.time())
    with closing(database()) as db, db:
        db.execute("INSERT INTO observations VALUES(?,?,?)", (kind, scope, json.dumps(body)))


def latest(kind: str, scope: str) -> Record:
    """Retrieve the most recent observation for one exact scope."""
    with closing(database()) as db:
        row = db.execute(
            "SELECT body FROM observations WHERE kind=? AND scope=? ORDER BY rowid DESC LIMIT 1",
            (kind, scope),
        ).fetchone()
        return dict(json.loads(row[0])) if row else {}


def fingerprint(data: Record) -> str:
    """Bind approvals to canonical, non-secret request digests."""
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def tooling() -> Record:
    """Record the resolved package and its trusted distribution manifest."""
    return {
        "version": tool_version(),
        "manifest": os.getenv("FORGE_PLATFORM_DIGEST", ""),
        "engine": hashlib.sha256(Path(__file__).with_name("cli.py").read_bytes()).hexdigest(),
    }


def checkout(root: Path) -> str:
    """Require a clean tracked, staged and untracked release checkout."""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Release evidence requires a clean checkout")
    return git("rev-parse", "HEAD")


def environment_receipt(root: Path, python: Path) -> Record:
    """Observe the exact interpreter and executable versions used for validation."""
    output = subprocess.check_output(
        [
            str(python),
            "-I",
            "-c",
            (
                "import json; from pathlib import Path; "
                "from forge_core.toolchain import tool_versions; "
                "from forge_ci_engine.environment import fingerprint; "
                "tools = tool_versions(); "
                "print(json.dumps(dict(tools=tools, fingerprint=fingerprint(Path.cwd(), tools=tools))))"
            ),
        ],
        cwd=root,
        text=True,
        timeout=60,
    )
    return dict(json.loads(output))


def validate(root: Path, repository: str) -> int:
    """Only the complete local release gate may issue a passing receipt."""
    sha = checkout(root)
    scope = f"{repository}@{sha}"
    runtime = Path(os.environ.get("FORGE_RUNTIME", sys.prefix))
    from forge_core.platform import project_environment

    python = project_environment(root, runtime) / "bin/python"
    if not python.exists():
        python = runtime / "bin/python"
    command = [str(python), "-I", "-m", "forge_ci", "validate", "--profile", "release"]
    receipt = {
        "revision": sha,
        "repository": repository,
        "tooling": tooling(),
        "command": command,
        "root": str(root.resolve()),
        "environment": environment_receipt(root, python),
        "state": "failed",
    }
    record("validation", scope, receipt)
    status = subprocess.call(
        command, cwd=root, stdout=sys.stderr, env=dict(os.environ, FORGE_CI_PYTHON=str(python))
    )
    if (
        not status
        and checkout(root) == sha
        and receipt["environment"] == environment_receipt(root, python)
    ):
        receipt["state"] = "verified"
        record("validation", scope, receipt)
        return 0
    return status or 1


def require_local(repository: str, sha: str) -> Record:
    """Reject stale, failed, missing or differently tooled evidence."""
    data = latest("validation", f"{repository}@{sha}")
    if (
        not re.fullmatch("[a-f0-9]{40}", sha)
        or data.get("revision") != sha
        or data.get("repository") != repository
        or data.get("tooling") != tooling()
        or data.get("state") != "verified"
        or not 0 <= time.time() - data["observed"] <= 86400
    ):
        raise ValueError("Missing or stale release validation. Run forge-release validate")
    try:
        python = Path(data["command"][0])
        if data.get("environment") != environment_receipt(Path(data["root"]), python):
            raise ValueError("Release validation environment changed; validate again")
    except (
        KeyError,
        IndexError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
        json.JSONDecodeError,
    ) as exc:
        raise ValueError("Cannot verify release validation environment") from exc
    return data
