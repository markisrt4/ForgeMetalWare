"""Verify checkout and installed distribution version compatibility."""

from importlib import metadata
from pathlib import Path

import pytest

from forge_ci.environment_health import verify_checkout_version


@pytest.mark.parametrize(
    ("installed", "expected_status"),
    [
        ("0.12.1", 0),
        ("0.12.0", 1),
        ("0.13.0", 1),
        (None, 1),
    ],
)
def test_checkout_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    installed: str | None,
    expected_status: int,
) -> None:
    """Require the installed Forge CI version to match its checkout."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "forge-ci"\nversion = "0.12.1"\n',
        encoding="utf-8",
    )

    def version(name: str) -> str:
        assert name == "forge-ci"
        if installed is None:
            raise metadata.PackageNotFoundError(name)
        return installed

    monkeypatch.setattr(metadata, "version", version)
    assert verify_checkout_version(tmp_path) == expected_status


def test_downstream_version(tmp_path: Path) -> None:
    """Ignore unrelated consumer application versions."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "consumer"\nversion = "9.0.0"\n',
        encoding="utf-8",
    )
    assert verify_checkout_version(tmp_path) == 0


def test_missing_project(tmp_path: Path) -> None:
    """Support native repositories without Python project metadata."""
    assert verify_checkout_version(tmp_path) == 0
