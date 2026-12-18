"""Regression tests for the release pin editor."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

EDITOR = (
    (Path(__file__).resolve().parents[1] / "development/sync_release_pins.sh")
    .read_text()
    .split("<<'PY'\n", 1)[1]
    .split("\nPY\n", 1)[0]
)


@pytest.mark.parametrize(
    ("source", "version", "success"),
    [
        ("version=0.8.1\n", "0.8.2", True),
        ("version=0.8.2\n", "0.8.2", True),
        ("version=0.9.0\n", "0.8.2", False),
        ("version=0.8.1\nversion=0.8.1\n", "0.8.2", False),
        ("missing pin\n", "0.8.2", False),
    ],
)
def test_release_pin_editor(tmp_path, source, version, success):
    path = tmp_path / "scripts/install_forge_ci.sh"
    path.parent.mkdir()
    path.write_text(source)
    result = subprocess.run(
        [sys.executable, "-I", "-", "installer", version],
        input=EDITOR,
        text=True,
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert (result.returncode == 0) is success
    assert path.read_text() == (f"version={version}\n" if success else source)


def test_release_targets_require_explicit_enrollment(tmp_path):
    from forge_ci.registry import release_targets

    registry = tmp_path / "repositories.toml"
    registry.write_text(
        "schema_version = 1\n"
        "[repositories.example]\nenabled = false\n"
        'release = { branch = "stable/v1", pins = "installer" }\n'
        "[repositories.other]\nenabled = true\n"
    )
    assert release_targets(registry, "example-org") == [("example", "stable/v1", "installer")]


@pytest.mark.parametrize("branch", ["main\tother", "../main", "foo//bar", "foo.lock"])
def test_release_targets_reject_invalid_refs(tmp_path, branch):
    from forge_ci.registry import release_targets

    registry = tmp_path / "repositories.toml"
    registry.write_text(
        "schema_version = 1\n[repositories.example]\n"
        f'release = {{ branch = {json.dumps(branch)}, pins = "installer" }}\n'
    )
    with pytest.raises(ValueError, match="Invalid release enrollment"):
        release_targets(registry, "example-org")
