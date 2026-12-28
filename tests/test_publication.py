"""Regression coverage for guarded correction publication."""

import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci.cli import main
from forge_ci.publish import Publication, git


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """Create a tracked checkout with a local bare upstream."""
    remote = tmp_path / "remote.git"
    root = tmp_path / "checkout"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True)
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Forge Test")
    git(root, "config", "user.email", "forge@example.invalid")
    (root / "source.py").write_text("value = 1\n")
    git(root, "add", "source.py")
    git(root, "commit", "-m", "initial")
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-u", "origin", "main")
    return root


def test_no_changes(checkout: Path) -> None:
    """A clean validation must not create a commit."""
    before = git(checkout, "rev-parse", "HEAD")
    publication = Publication(checkout)
    publication.capture()
    assert publication.finish() == 0
    assert git(checkout, "rev-parse", "HEAD") == before


def test_validated_changes(checkout: Path) -> None:
    """Only the captured corrections reach the upstream."""
    publication = Publication(checkout)
    (checkout / "source.py").write_text("value = 2\n")
    publication.capture()
    assert publication.finish() == 0
    assert git(checkout, "rev-parse", "HEAD") == git(checkout, "rev-parse", "@{upstream}")
    assert git(checkout, "show", "HEAD:source.py") == b"value = 2\n"


def test_mutation_rejected(checkout: Path) -> None:
    """Changes after capture cannot be published."""
    before = git(checkout, "rev-parse", "HEAD")
    publication = Publication(checkout)
    (checkout / "source.py").write_text("value = 2\n")
    publication.capture()
    (checkout / "source.py").write_text("value = 3\n")
    with pytest.raises(ValueError, match="changed during validation"):
        publication.finish()
    assert git(checkout, "rev-parse", "HEAD") == before


def test_untracked_mutation_rejected(checkout: Path) -> None:
    """New untracked files invalidate publication."""
    publication = Publication(checkout)
    publication.capture()
    (checkout / "unexpected.py").write_text("value = 3\n")
    with pytest.raises(ValueError, match="Only unstaged modifications"):
        publication.finish()


@pytest.mark.parametrize(
    "language,failure",
    [
        ("cpp", "none"),
        ("cpp", "native"),
        ("mixed", "none"),
        ("mixed", "native"),
        ("mixed", "python"),
    ],
)
def test_native_cli_publication(
    checkout: Path, language: str, failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise real formatting, validation and publication to a bare remote."""
    for tool in ("cmake", "ctest", "clang-format", "clang-tidy", "c++"):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} unavailable")
    (checkout / "src").mkdir()
    valid = failure == "none"
    result = int(failure == "native")
    (checkout / "src/main.cpp").write_text(f"int main(){{return {result};}}\n")
    (checkout / ".clang-format").write_text("BasedOnStyle: LLVM\n")
    (checkout / ".gitignore").write_text("build/\n")
    (checkout / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.24)\n"
        "project(fixture LANGUAGES CXX)\n"
        "add_executable(fixture src/main.cpp)\n"
        "enable_testing()\nadd_test(NAME fixture COMMAND fixture)\n"
    )
    config = f'schema_version = 1\nlanguage = "{language}"\n'
    if language == "mixed":
        config += '[quality]\nstages = ["check", "test"]\n'
        (checkout / "pyproject.toml").write_text('[project]\nname = "fixture"\nversion = "0.1.0"\n')
        (checkout / "source.py").write_text("value=1\n")
        expected = 2 if failure == "python" else 1
        (checkout / "test_fixture.py").write_text(
            f"from source import value\n\n\ndef test_fixture():\n    assert value == {expected}\n"
        )
        (checkout / ".gitignore").write_text(
            "build/\n__pycache__/\n.pytest_cache/\n.ruff_cache/\n.venv-quality/\n"
        )
    config += '[native]\nsource_roots = ["src"]\n'
    (checkout / "forge-ci.toml").write_text(config)
    git(checkout, "add", ".")
    git(checkout, "commit", "-m", "native fixture")
    git(checkout, "push")
    before = git(checkout, "rev-parse", "HEAD")
    # Exercise local publication only inside the isolated bare-remote fixture.
    with monkeypatch.context() as local:
        local.delenv("CI", raising=False)
        local.delenv("GITHUB_ACTIONS", raising=False)
        local.setattr(sys, "argv", ["forge-ci", "--repo", str(checkout), "fix", "--push"])
        assert main(_environment_checked=True) == int(not valid)
    after = git(checkout, "rev-parse", "HEAD")
    assert (after != before) is valid
    assert after == git(checkout, "rev-parse", "@{upstream}")
    if valid:
        if language == "mixed":
            assert git(checkout, "show", "HEAD:source.py") == b"value = 1\n"
        assert git(checkout, "show", "HEAD:src/main.cpp") == (b"int main() { return 0; }\n")


@pytest.mark.parametrize("hosted_flag", ["CI", "GITHUB_ACTIONS"])
def test_hosted_publication_rejected(
    checkout: Path, hosted_flag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hosted qualification must not authorize correction publication."""
    monkeypatch.setenv(hosted_flag, "true")
    before = git(checkout, "rev-parse", "HEAD")
    (checkout / "source.py").write_text("value=2\n")
    with (
        patch.object(sys, "argv", ["forge-ci", "--repo", str(checkout), "fix", "--push"]),
        pytest.raises(SystemExit) as error,
    ):
        main(_environment_checked=True)
    assert error.value.code == 2
    assert git(checkout, "rev-parse", "HEAD") == before
    assert git(checkout, "rev-parse", "@{upstream}") == before
    assert (checkout / "source.py").read_text() == "value=2\n"
