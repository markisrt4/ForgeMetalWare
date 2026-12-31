"""Coordinate release and maintenance writers across linked Git worktrees."""

import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path


@contextmanager
def repository_writer(root: Path) -> Iterator[bool]:
    """Let the OS release the SQLite writer reservation even after abrupt exit."""
    directory = subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=root,
        text=True,
        timeout=10,
    ).strip()
    path = Path(directory) / "forge-writer.sqlite3"
    if path.is_symlink():
        raise ValueError("Unsafe repository lock")
    try:
        connection = sqlite3.connect(path, timeout=0)
    except sqlite3.Error as exc:
        raise ValueError("Cannot open repository lock") from exc
    with closing(connection):
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise ValueError("Cannot reserve repository") from exc
            yield False
        else:
            yield True
