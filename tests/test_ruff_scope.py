"""Regression tests for managed Ruff command ownership."""

import subprocess
from pathlib import Path

import pytest

from forge_ci.ruff_scope import scoped_commands


def test_scoped_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep configured exclusions and foreign repositories outside every Ruff stage."""
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    for name in ("src/main.py", "excluded.py", "nested/bad.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("import os\n")
    subprocess.run(
        ["git", "init"], cwd=tmp_path / "nested", check=True, capture_output=True
    )

    def discover(*args: object, **kwargs: object) -> str:
        return f"{tmp_path / 'src/main.py'}\n{tmp_path / 'nested/bad.py'}\n"

    monkeypatch.setattr(subprocess, "check_output", discover)
    # Keep real Git metadata discovery separate from the simulated Ruff inventory.
    from forge_ci_engine.source_scope import SourceScope

    monkeypatch.setattr(
        "forge_ci.ruff_scope.resolve_scope",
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
    with pytest.raises(ValueError, match="Forwarded Ruff"):
        scoped_commands(tmp_path, [["ruff", "check", "--", "excluded.py"]], "ruff")
    empty = scoped_commands(tmp_path, [["ruff", "format", str(tmp_path / "nested")]], "ruff")
    assert empty[0][0] != "ruff"
