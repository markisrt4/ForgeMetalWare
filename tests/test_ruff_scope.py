"""Regression tests for managed Ruff command ownership."""

import subprocess
from pathlib import Path

import pytest

from forge_ci.environment import ruff_executable
from forge_ci.ruff_scope import scoped_commands


def test_scoped_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep configured exclusions and foreign repositories outside every Ruff stage."""
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    for name in ("src/main.py", "excluded.py", "nested/bad.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("import os\n")
    subprocess.run(["git", "init"], cwd=tmp_path / "nested", check=True, capture_output=True)

    def discover(*args: object, **kwargs: object) -> str:
        return f"{tmp_path / 'src/main.py'}\n{tmp_path / 'nested/bad.py'}\n"

    monkeypatch.setattr(subprocess, "check_output", discover)
    # Keep real Git metadata discovery separate from the simulated Ruff inventory.
    from forge_ci_engine.source_scope import SourceScope

    monkeypatch.setattr(
        "forge_ci.ruff_scope.configured_scope",
        lambda root: SourceScope(root, (Path("src/main.py"), Path("excluded.py")), ()),
    )
    plan = [
        ["ruff", "check", "."],
        ["ruff", "check", "--isolated", "."],
        ["ruff", "check", "--fix", "."],
        ["ruff", "format", "."],
        ["ruff", "check", "--isolated", str(tmp_path / "src")],
    ]
    result = scoped_commands(tmp_path, plan, "ruff")
    assert len(result) == len(plan)
    assert all(command[-2:] == ["--", str(tmp_path / "src/main.py")] for command in result)
    assert scoped_commands(tmp_path, [["ruff", "check", "--", "src"]], "ruff") == [
        ["ruff", "check", "--", str(tmp_path / "src/main.py")]
    ]
    with pytest.raises(ValueError, match="Forwarded Ruff"):
        scoped_commands(tmp_path, [["ruff", "check", "--", "excluded.py"]], "ruff")
    empty = scoped_commands(tmp_path, [["ruff", "format", str(tmp_path / "nested")]], "ruff")
    assert empty[0][0] != "ruff"
    with pytest.raises(ValueError, match="no owned configured inputs"):
        scoped_commands(
            tmp_path,
            [["ruff", "check", "--fix", str(tmp_path / "nested")]],
            "ruff",
            require_correction=True,
        )


def test_real_correction_containment(tmp_path: Path) -> None:
    """Correct owned files without mutating excluded or foreign files."""
    root = tmp_path / "consumer"
    root.mkdir()
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    (root / "ruff.toml").write_text('extend-exclude = ["excluded"]\n')
    original = b"import os\nvalue=1\n"
    for name in ("owned.py", "excluded/bad.py", "nested/bad.py", "vendor/bad.py"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(original)
    for name in ("nested", "vendor"):
        subprocess.run(["git", "init"], cwd=root / name, check=True, capture_output=True)
    subprocess.run(
        ["git", "update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",vendor"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    executable = ruff_executable()
    plan = scoped_commands(
        root,
        [
            ["ruff", "check", "--fix", "--no-unsafe-fixes", "."],
            ["ruff", "format", "."],
        ],
        executable,
    )
    for command in plan:
        subprocess.run([executable, *command[1:]], cwd=root, check=True, capture_output=True)
    assert (root / "owned.py").read_bytes() == b"value = 1\n"
    for name in ("excluded/bad.py", "nested/bad.py", "vendor/bad.py"):
        assert (root / name).read_bytes() == original
