"""Regression coverage for consumer source ownership."""

import subprocess
from pathlib import Path

import pytest

from forge_ci_engine.source_scope import resolve_scope


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _file(root: Path, name: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("value = 1\n")
    return path


def test_scope_boundaries(tmp_path: Path) -> None:
    """Exclude configured, foreign, ignored and indirect paths."""
    root = tmp_path / "consumer"
    root.mkdir()
    _git(root, "init")
    _file(root, "src/main.py")
    _file(root, "excluded/bad.py")
    _file(root, "subsystem/main.py")
    _file(root, "tracked.py")
    _git(root, "add", "tracked.py")
    (root / ".gitignore").write_text("ignored/\n")
    _file(root, "ignored/bad.py")
    nested = root / "nested"
    nested.mkdir()
    _git(nested, "init")
    _file(nested, "bad.py")
    (root / "link.py").symlink_to(root / "src/main.py")
    scope = resolve_scope(root, exclusions=("excluded",), subsystems=("subsystem",))
    assert set(scope.files) == {Path(".gitignore"), Path("src/main.py"), Path("tracked.py")}
    reasons = dict(scope.excluded)
    assert reasons[Path("excluded/bad.py")] == "configured exclusion"
    assert reasons[Path("subsystem/main.py")] == "independent subsystem"
    assert reasons[Path("nested")] == "nested Git repository"
    assert reasons[Path("link.py")] == "symbolic link"


def test_submodule_boundary(tmp_path: Path) -> None:
    """Exclude initialized and deinitialized Git submodules."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init")
    _file(upstream, "bad.py")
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
    for initialized in (True, False):
        if not initialized:
            _git(root, "submodule", "deinit", "-f", "vendor")
        scope = resolve_scope(root)
        assert dict(scope.excluded)[Path("vendor")] == "Git submodule"
        assert all("vendor" not in path.parts for path in scope.files)


def test_invalid_exclusion(tmp_path: Path) -> None:
    """Reject patterns that escape the consumer root."""
    _git(tmp_path, "init")
    with pytest.raises(ValueError, match="Invalid scope exclusion"):
        resolve_scope(tmp_path, exclusions=("../outside",))
