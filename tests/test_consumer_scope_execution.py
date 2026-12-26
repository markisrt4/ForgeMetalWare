"""Exercise scoped validation and corrections against real Git ownership boundaries."""

import subprocess
import sys
from pathlib import Path

import pytest

from forge_ci.static_commands import validator
from forge_ci_engine.check_docstrings import apply_fixes, documentation_errors
from forge_ci_engine.check_markdown_links import inspect_links
from forge_ci_engine.check_mermaid_legends import missing_legends
from forge_ci_engine.source_scope import configured_scope, scope_report


def _git(root: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True)


@pytest.fixture
def consumer(tmp_path: Path) -> Path:
    """Build a consumer with separate Git and policy ownership boundaries."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init")
    (upstream / "test_bad.py").write_text("raise RuntimeError('foreign test')\n")
    _git(upstream, "add", ".")
    _git(
        upstream,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        "fixture",
    )
    root = tmp_path / "consumer"
    root.mkdir()
    _git(root, "init")
    _git(root, "-c", "protocol.file.allow=always", "submodule", "add", str(upstream), "vendor")
    (root / "forge-ci.toml").write_text(
        '[scope]\nexclude = ["excluded"]\nsubsystems = ["component"]\n'
    )
    for name in ("excluded", "component", "nested"):
        directory = root / name
        directory.mkdir()
        (directory / "test_bad.py").write_text("raise RuntimeError('foreign test')\n")
        (directory / "conftest.py").write_text("raise RuntimeError('foreign conftest')\n")
        (directory / "README.md").write_text("[Broken](missing.md)\n\n```mermaid\na-->b\n```\n")
    _git(root / "nested", "init")
    (root / "component/forge-ci.toml").write_text("[scope]\n")
    (root / "test_good.py").write_text(
        '"""! @brief Owned tests."""\ndef test_pass():\n'
        '    """! @brief Validate ownership."""\n    assert True\n'
    )
    (root / "README.md").write_text("# Owned documentation\n")
    return root


def test_scope_across_documentation_and_size(consumer: Path) -> None:
    """Never validate or edit documentation beyond the resolved consumer boundary."""
    scope = configured_scope(consumer)
    assert Path("test_good.py") in scope.files
    report = scope_report(scope)
    for reason in ("configured exclusion", "independent subsystem", "nested Git", "Git submodule"):
        assert reason in report
    assert Path("test_bad.py") in configured_scope(consumer / "component").files
    original = {
        directory: (consumer / directory / "test_bad.py").read_bytes()
        for directory in ("excluded", "component", "nested", "vendor")
    }
    assert not documentation_errors(consumer)
    assert not inspect_links(consumer)[0]
    assert not missing_legends(consumer, "forge-diagram-legend")
    assert apply_fixes(consumer) == 0
    for directory, content in original.items():
        assert (consumer / directory / "test_bad.py").read_bytes() == content
    # Failure-sized excluded files must not be visible even in the hosted engine.
    (consumer / "excluded/large.py").write_text("# excluded\n" * 501)
    engine = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        validator(
            "forge_ci.module_size", "--root", str(consumer), "--max-lines", "500", engine=engine
        ),
        cwd=consumer,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_pytest_collection_respects_scope(consumer: Path) -> None:
    """Do not even import excluded or foreign conftests and test modules."""
    result = subprocess.run(
        [sys.executable, "-I", "-m", "pytest", "-p", "forge_ci.pytest_scope", "-q"],
        cwd=consumer,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_mypy_scope(consumer: Path) -> None:
    """Exclude foreign typing targets while retaining mandatory strict flags."""
    from forge_ci.mypy_scope import scoped_arguments

    (consumer / "pyproject.toml").write_text('[tool.mypy]\nfiles = ["."]\n')
    selected = scoped_arguments(consumer, ["--strict", "--no-native-parser"])
    assert "--strict" in selected
    assert "--no-native-parser" in selected
    assert "test_good.py" in selected
    assert all(not argument.endswith("test_bad.py") for argument in selected)
