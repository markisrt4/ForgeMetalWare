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


@pytest.mark.parametrize("failure", ["none", "validation", "push"])
def test_managed_ruff_publication(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Drive the CLI and correction adapter, intercepting Git publication and qualification."""
    from unittest.mock import Mock

    from forge_ci import cli, environment, maintenance, publish

    for flag in ("CI", "GITHUB_ACTIONS", "FORGE_TERMINAL_OWNER"):
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "off")
    (checkout / "forge-ci.toml").write_text('schema_version=1\nlanguage="python"\n')
    (checkout / "forge-maintenance.toml").write_text("apply=true\npublish=true\n")
    (checkout / "pyproject.toml").write_text('[project]\nname = "fixture"\nversion = "0.1.0"\n')
    original = "import os\nvalue=1\n"
    source = checkout / "source.py"
    source.write_text(original)
    git(checkout, "add", "-A")
    git(checkout, "commit", "-m", "managed fixture")
    monkeypatch.setattr(environment, "selected_python", lambda root: Path(sys.executable))
    monkeypatch.setattr(maintenance, "tools", Mock())
    monkeypatch.setattr(cli, "qualify_environment", Mock(return_value=None))
    monkeypatch.setattr(publish, "preflight", Mock())
    arguments = ["forge-ci", "--repo", str(checkout), "quality", "--push", "--plain"]
    monkeypatch.setattr(sys, "argv", arguments)
    events: list[str] = []

    def qualify(root: Path, env: dict[str, str], report: object, command: list[str]) -> int:
        assert root == checkout and source.read_text() == "value = 1\n"
        assert "--no-fix" in command and command[command.index("--profile") + 1] == "full"
        events.append("validate")
        return 7 if failure == "validation" else 0

    def intercept(root: Path, *args: str, env: dict[str, str] | None = None) -> bytes:
        if args[0] == "fetch":
            return b""
        if args[0] == "commit":
            events.append("commit")
            assert git(root, "show", ":source.py") == b"value = 1\n"
        if args[0] == "push":
            events.append("push")
            revision = git(root, "rev-parse", "HEAD").decode().strip()
            assert args == ("push", "--", "origin", f"{revision}:refs/heads/main")
            if failure == "push" and events.count("push") == 1:
                raise ValueError("simulated push failure")
            return b""
        return git(root, *args, env=env)

    monkeypatch.setattr(maintenance, "stream_command", qualify)
    monkeypatch.setattr(publish, "git", Mock(side_effect=intercept))
    result = main()
    if failure == "validation":
        assert result == 7 and events == ["validate"]
        assert source.read_text() == original
    else:
        assert events == ["validate", "commit", "push"]
        if failure == "push":
            assert result != 0
            assert main() == 0
            assert events == ["validate", "commit", "push", "validate", "push"]
        else:
            assert result == 0


def test_retry_requires_matching_evidence(checkout: Path) -> None:
    """An unrelated local commit cannot be retried as a correction."""
    (checkout / "source.py").write_text("value = 3\n")
    git(checkout, "commit", "-am", "unrelated edit")
    with patch("forge_ci.publish.preflight"):
        transaction = Publication(checkout, include_existing=True)
    with pytest.raises(ValueError, match="receipt"):
        transaction.require_retry_receipt()


@pytest.mark.parametrize("hosted", [True, False])
def test_explicit_fix_cannot_become_read_only(
    hosted: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CI", str(hosted))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    args = ["forge-ci", "fix", "--plain"]
    if not hosted:
        args.extend(["--profile", "release"])
    with patch.object(sys, "argv", args), pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "Cannot apply corrections" in capsys.readouterr().err
