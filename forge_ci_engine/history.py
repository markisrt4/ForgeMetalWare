"""Bounded local scheduling observations, never validation evidence."""

import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from statistics import median


def history(
    root: Path, selection: list[str], limit: int, elapsed: float | None = None
) -> int:
    """Prefer a faster observed allocation only after repeated comparable runs."""
    directory = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache") / "forge-ci"
    key = hashlib.sha256(json.dumps([str(root), selection]).encode()).hexdigest()
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (
            closing(
                sqlite3.connect(directory / "scheduling-v1.sqlite", timeout=0.1)
            ) as db,
            db,
        ):
            db.execute(
                "CREATE TABLE IF NOT EXISTS samples (suite TEXT, workers INTEGER, duration REAL, stamp REAL)"
            )
            cutoff = time.time() - 14 * 86400
            if elapsed is not None:
                db.execute(
                    "INSERT INTO samples VALUES (?,?,?,?)",
                    (key, limit, elapsed, time.time()),
                )
                db.execute(
                    "DELETE FROM samples WHERE stamp<? OR rowid IN (SELECT rowid FROM samples ORDER BY rowid DESC LIMIT -1 OFFSET 1024)",
                    (cutoff,),
                )
                return limit
            samples: dict[int, list[float]] = {}
            for workers, seconds in db.execute(
                "SELECT workers,duration FROM samples WHERE suite=? AND stamp>=? AND workers BETWEEN 1 AND ? ORDER BY rowid DESC",
                (key, cutoff, limit),
            ):
                if type(workers) is int and isinstance(seconds, float) and seconds > 0:
                    samples.setdefault(workers, []).append(seconds)
            typical = {
                n: median(values[:5])
                for n, values in samples.items()
                if len(values) >= 2
            }
            if limit in typical:
                best = min(typical, key=lambda n: typical[n])
                if typical[best] < typical[limit] * 0.95:
                    return best
    except (OSError, sqlite3.Error):
        pass
    return limit
