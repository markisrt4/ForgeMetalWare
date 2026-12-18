"""Exercise release selection protection in real pytest subprocesses."""

import os
import subprocess
import sys

import pytest


@pytest.mark.parametrize("option", ["--collect-only", "-k example", "-m slow", "--lf"])
def test_release_rejects_partial_runs(tmp_path, option):
    (tmp_path / "test_example.py").write_text("def test_example(): pass\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "forge_ci_engine.telemetry",
            "--forge-release-validation",
        ],
        env={**os.environ, "PYTEST_ADDOPTS": option},
        cwd=tmp_path,
        check=False,
        timeout=20,
        capture_output=True,
    )
    assert result.returncode == 4
    assert b"Release validation forbids" in result.stderr
