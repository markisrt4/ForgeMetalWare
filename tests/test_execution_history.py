"""Exercise scoped history and safe publication failures."""

import io
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci.publish import git
from forge_core.diagnostic_store import DiagnosticStore
from forge_core.executions import record


@pytest.mark.parametrize("operation", ["fetch", "push"])
def test_git_error(tmp_path: Path, operation: str) -> None:
    """Keep the reason without retaining URL credentials."""
    failure = subprocess.CalledProcessError(
        128,
        "git",
        stderr=b"fatal: cannot reach https://u:unsafe@host/path\nAuthorization: unsafe",
    )
    with (
        patch("subprocess.check_output", side_effect=failure),
        pytest.raises(ValueError) as error,
    ):
        git(tmp_path, operation)
    assert f"git {operation} exited 128: fatal: cannot reach" in str(error.value)
    assert "unsafe" not in str(error.value)


def test_resolution(tmp_path: Path) -> None:
    """Deduplicate a failing line and require a passing rerun of that gate."""
    with patch(
        "forge_core.diagnostic_store.scope", return_value=(tmp_path / "db", "main")
    ):
        store = DiagnosticStore(tmp_path)
        for name, code in [("pytest", 1), ("pytest", 1), ("ruff", 0), ("pytest", 0)]:
            record(
                tmp_path,
                "python",
                [(name, "FAIL" if code else "PASS", 0.0, code)],
                code,
                io.BytesIO(b"failed\nfailed\n"),
                [(name, 0, 14)] if code else [],
                "quality",
            )
            with store.connect() as db:
                assert db.execute(
                    "SELECT COUNT(*) FROM issues WHERE resolved IS NULL"
                ).fetchone()[0] == int(bool(code) or name == "ruff")
        store.clear()
        assert store.history() == {"executions": [], "issues": []}


def test_parallel_stores(tmp_path: Path) -> None:
    """Independent writers must retain every completed execution."""
    from concurrent.futures import ThreadPoolExecutor

    def writer(index: int) -> None:
        record(
            tmp_path,
            "native",
            [("build", "FAIL", 0.0, 1)],
            1,
            io.BytesIO(b"failure"),
            [("build", 0, 7)],
            str(index),
        )

    with patch(
        "forge_core.diagnostic_store.scope", return_value=(tmp_path / "db", "main")
    ):
        store = DiagnosticStore(tmp_path)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(writer, range(10)))
        with store.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM executions").fetchone()[0] == 10
