"""Verify generated policies against execution preflight for consumer layouts."""

import tomllib
from pathlib import Path

import pytest

from forge_ci.consumer_policy import initialize, preflight_policy


@pytest.mark.parametrize(
    ("language", "profile", "layout"),
    [
        ("python", "library", "src/example/__init__.py"),
        ("python", "library", "example/__init__.py"),
        ("python", "application", "main.py"),
        ("c", "library", "src/example.c"),
        ("cpp", "library", "src/example.cpp"),
        ("mixed", "library", "src/example/__init__.py"),
    ],
)
def test_generated_policy(tmp_path: Path, language: str, profile: str, layout: str) -> None:
    """Generate complete valid policies without modifying dry-run inputs."""
    source = tmp_path / layout
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("")
    if language in {"python", "mixed"}:
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "example"\nversion = "0.1.0"\n'
            '[project.optional-dependencies]\ndev = []\n'
        )
    if language in {"c", "cpp", "mixed"}:
        (tmp_path / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\n")
    if language == "mixed":
        (tmp_path / "src/example.cpp").write_text("")
    config = tmp_path / "forge-ci.toml"
    assert initialize(tmp_path, profile=profile, dry_run=True) == 0
    assert not config.exists()
    assert not (tmp_path / "Doxyfile").exists()
    assert initialize(tmp_path, profile=profile) == 0
    original = config.read_text()
    parsed = tomllib.loads(original)
    assert parsed["language"] == language
    assert parsed["profile"] == profile
    preflight_policy(tmp_path, parsed)
    if language in {"python", "mixed"}:
        assert parsed["quality"]["module_root"] == (
            "." if layout == "main.py" else layout.split("/")[0]
        )
        assert ("build" in parsed["quality"]["stages"]) == (profile == "library")
    if language in {"c", "cpp", "mixed"}:
        assert (tmp_path / ".clang-format").is_file()
        assert (tmp_path / "Doxyfile").is_file()
    assert initialize(tmp_path, update=True) == 0
    assert config.read_text() == original


def test_update_preserves_choices(tmp_path: Path) -> None:
    """Preserve comments and explicit configuration while adding missing requirements."""
    (tmp_path / "pyproject.toml").write_text("")
    config = tmp_path / "forge-ci.toml"
    original = (
        '# Existing consumer\nschema_version = 1\nlanguage = "python"\n'
        '\n[scope]\nexclude = ["vendor"] # External code\n'
        "\n[testing]\nparallel = true\nmax_workers = 2\n"
    )
    config.write_text(original)
    assert initialize(tmp_path, update=True, dry_run=True) == 0
    assert config.read_text() == original
    assert initialize(tmp_path, update=True) == 0
    updated = config.read_text()
    assert "# Existing consumer" in updated
    assert 'exclude = ["vendor"] # External code' in updated
    policy = tomllib.loads(updated)
    assert policy["testing"]["parallel"] is True
    assert policy["testing"]["max_workers"] == 2
    assert policy["scope"]["exclude"] == ["vendor"]
    preflight_policy(tmp_path, policy)


def test_invalid_policy_does_not_get_replaced(tmp_path: Path) -> None:
    """Explain invalid mandatory settings without rewriting explicit user choices."""
    (tmp_path / "pyproject.toml").write_text("")
    config = tmp_path / "forge-ci.toml"
    original = 'schema_version = 1\nlanguage = "python"\n[quality]\nstages = ["check"]\n'
    config.write_text(original)
    with pytest.raises(ValueError, match="mandatory"):
        initialize(tmp_path, update=True)
    assert config.read_text() == original
