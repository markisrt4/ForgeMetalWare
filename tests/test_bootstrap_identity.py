"""Verify bootstrap artifact identity without network access."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

BOOTSTRAP = Path(__file__).resolve().parents[1] / "scripts/bootstrap_quality.sh"

DIGEST = "a" * 64


@pytest.mark.parametrize(
    ("installed_version", "origin", "expected"),
    [
        (
            "0.12.4",
            {"archive_info": {"hashes": {"sha256": DIGEST}}},
            0,
        ),
        (
            "0.12.4",
            {"archive_info": {"hash": f"sha256={DIGEST}"}},
            0,
        ),
        (
            "0.12.4",
            {"archive_info": {"hashes": {"sha256": "b" * 64}}},
            1,
        ),
        (
            "0.12.3",
            {"archive_info": {"hashes": {"sha256": DIGEST}}},
            1,
        ),
        ("0.12.4", {}, 1),
        ("0.12.4", None, 1),
        ("0.12.4", {"dir_info": {"editable": True}}, 1),
        ("0.12.4", {"vcs_info": {"vcs": "git"}}, 1),
        ("0.12.4", {"archive_info": None}, 1),
        (None, {}, 1),
    ],
)
def test_installed_wheel_identity(installed_version, origin, expected):
    source = BOOTSTRAP.read_text()
    start = source.index("installed_wheel_matches() {")
    end = source.index("\ninstall_verified_wheel()", start)
    function = source[start:end]
    probe = function.split("<<'PYTHON'\n", 1)[1]
    probe = probe.split("\nPYTHON", 1)[0]

    fixture = f"""
from unittest.mock import patch, Mock
from importlib.metadata import PackageNotFoundError

dist = Mock()
dist.version = {installed_version!r}
dist.read_text.return_value = {json.dumps(origin) if origin is not None else None!r}
if dist.version is None:
    replacement = Mock(
        side_effect=PackageNotFoundError("forge-ci")
    )
else:
    replacement = Mock(return_value=dist)

with patch("importlib.metadata.distribution", replacement):
    exec({probe!r})
"""

    result = subprocess.run(
        [sys.executable, "-I", "-c", fixture, "0.12.4", DIGEST],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == expected, result.stderr
