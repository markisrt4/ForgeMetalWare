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


@pytest.mark.parametrize("fault", ["trust", "path", "link", "checksum", "duplicate"])
def test_offline_dependency_rejection(tmp_path: Path, fault: str) -> None:
    """Reject invalid offline bundles before environment changes or pip execution."""
    import hashlib
    import os

    assets = tmp_path / "assets"
    assets.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (tmp_path / "forge-ci.toml").write_text('language = "cpp"\n')
    wheel = assets / "forge_ci-0.12.12-py3-none-any.whl"
    wheel.write_bytes(b"fixture")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    release = f"{digest}  {wheel.name}\n".encode()
    (assets / "SHA256SUMS").write_bytes(release)
    name = "example-1-py3-none-any.whl"
    dependency = assets / name
    if fault == "link":
        dependency.symlink_to(wheel)
    else:
        dependency.write_bytes(b"changed" if fault == "checksum" else wheel.read_bytes())
    if fault == "path":
        name = "../" + name
    manifest = f"{digest}  {name}\n".encode() * (2 if fault == "duplicate" else 1)
    (assets / "WHEELS.sha256").write_bytes(manifest)
    env = dict(
        os.environ,
        TMPDIR=str(scratch),
        FORGE_CI_OFFLINE=str(assets),
        FORGE_CI_REGISTER_COMMANDS="0",
        FORGE_CI_DIST_REPOSITORY="example/tool",
        FORGE_CI_MANIFEST_SHA256=hashlib.sha256(release).hexdigest(),
        FORGE_CI_WHEELS_SHA256=DIGEST if fault == "trust" else hashlib.sha256(manifest).hexdigest(),
    )
    result = subprocess.run(
        ["bash", str(BOOTSTRAP), "0.12.12", str(tmp_path)],
        env=env,
        capture_output=True,
    )
    assert result.returncode != 0
    assert not (tmp_path / ".venv-quality").exists()
    assert not list(scratch.iterdir())
