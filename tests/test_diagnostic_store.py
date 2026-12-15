"""Regression coverage for persistent diagnostic reports."""

import subprocess
from pathlib import Path

from forge_core.diagnostic_store import DiagnosticStore


def git(root: Path, *args: str) -> None:
    """Execute a local Git fixture operation."""
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def test_retained_reports(tmp_path: Path) -> None:
    """Retain distinct reports across independent store instances."""
    git(tmp_path, "init")
    git(
        tmp_path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "--allow-empty",
        "-m",
        "Initial",
    )
    store = DiagnosticStore(tmp_path)
    store.append(b"first failure")
    store.append(b"second failure")
    store.append(b"first failure")
    reopened = DiagnosticStore(tmp_path)
    assert reopened.reports() == [b"first failure", b"second failure"]
    assert reopened.render(last=True) == b"second failure"
    assert b"first failure" in reopened.render()
    git(tmp_path, "switch", "-c", "other")
    other = DiagnosticStore(tmp_path)
    assert not other.reports()
    other.append(b"other failure")
    other.clear()
    assert not other.reports()
    assert len(store.reports()) == 2
