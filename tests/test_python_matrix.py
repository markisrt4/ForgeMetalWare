"""Exercise Python matrix selection against an offline runner catalog."""

import json
from pathlib import Path

import pytest

from development.python_matrix import supported_versions


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    """Create deliberately unsorted available builds and unavailable variants."""
    path = tmp_path / "catalog.json"
    linux = {"platform": "linux", "arch": "x64", "platform_version": "24.04"}
    stable = ("3.12.2", "3.13.4", "3.11.13", "3.12.10", "3.12.8", "3.14.2")
    path.write_text(
        json.dumps(
            [
                *({"version": version, "stable": True, "files": [linux]} for version in stable),
                {"version": "3.12.99", "stable": False, "files": [linux]},
                {
                    "version": "3.12.98",
                    "stable": True,
                    "files": [linux | {"arch": "arm64"}],
                },
                {
                    "version": "3.12.97",
                    "stable": True,
                    "files": [linux | {"platform_version": "22.04"}],
                },
            ]
        )
    )
    return path


@pytest.mark.parametrize(
    ("repository", "requirement", "expected"),
    [
        ("library", ">=3.11", ["3.11.13", "3.12.10", "3.13.4"]),
        ("libNavigationForge", ">=3.12", ["3.12.10", "3.13.4"]),
        ("library", ">=3.11,<3.13", ["3.11.13", "3.12.10"]),
        ("library", ">=3.12.7,<3.12.9", ["3.12.8"]),
        ("library", ">=3.12,!=3.12.10,<3.13", ["3.12.8"]),
        ("library", "!=3.12.*", ["3.11.13", "3.13.4"]),
        ("library", "~=3.12.2", ["3.12.10"]),
        ("library", "~=3.12", ["3.12.10", "3.13.4"]),
        ("library", "==3.12.*", ["3.12.10"]),
        ("library", "==3.12.2", ["3.12.2"]),
        ("library", ">3.12", ["3.12.10", "3.13.4"]),
        ("library", "<=3.12.2,>=3.12", ["3.12.2"]),
        ("OpenRoadCode", ">=3.11", ["3.12.10"]),
        ("OpenRoadCode", ">=3.13", []),
        ("library", "==3.12.7", []),
        ("library", ">=3.14", []),
    ],
)
def test_python_matrix(
    tmp_path: Path,
    catalog: Path,
    repository: str,
    requirement: str,
    expected: list[str],
) -> None:
    """Choose the highest compatible published patch in each supported minor."""
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text(f'[project]\nrequires-python = "{requirement}"\n')
    if expected:
        assert supported_versions(manifest, repository, catalog, "24.04") == expected
    else:
        with pytest.raises(ValueError, match="No hosted Python versions"):
            supported_versions(manifest, repository, catalog, "24.04")


@pytest.mark.parametrize("has_manifest", [True, False])
def test_openroadcode_without_project_metadata(
    tmp_path: Path, catalog: Path, has_manifest: bool
) -> None:
    """Apply the approved application policy to a tools-only manifest or absent file."""
    manifest = tmp_path / "pyproject.toml"
    if has_manifest:
        manifest.write_text("[tool.ruff]\nforce-exclude = true\n")
    assert supported_versions(manifest, "OpenRoadCode", catalog, "24.04") == ["3.12.10"]


def test_missing_library_manifest(tmp_path: Path, catalog: Path) -> None:
    """Require a library manifest to select its hosted matrix."""
    with pytest.raises(ValueError, match="Missing hosted Python manifest"):
        supported_versions(tmp_path / "pyproject.toml", "library", catalog, "24.04")
