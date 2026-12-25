"""Regression tests for quality environment provisioning."""

from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci.environment import provision, quality_python, selected_python


def test_create_environment(tmp_path: Path) -> None:
    with patch("forge_ci.environment.subprocess.run") as run:
        assert provision(tmp_path) == quality_python(tmp_path)
        assert run.call_count == 1
        assert run.call_args.kwargs["check"] is True


def test_reuse_environment(tmp_path: Path) -> None:
    interpreter = quality_python(tmp_path)
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    (tmp_path / ".venv-quality" / "pyvenv.cfg").touch()
    with patch("forge_ci.environment.subprocess.run") as run:
        assert provision(tmp_path) == interpreter
        run.assert_not_called()


def test_reject_incomplete_environment(tmp_path: Path) -> None:
    (tmp_path / ".venv-quality").mkdir()
    with pytest.raises(ValueError, match="incomplete"):
        provision(tmp_path)


def test_reject_symlink_environment(tmp_path: Path) -> None:
    target = tmp_path / "other"
    target.mkdir()
    (tmp_path / ".venv-quality").symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        provision(tmp_path)


def test_host_runtime_never_becomes_project_environment(tmp_path, monkeypatch):
    from forge_ci import environment

    monkeypatch.delenv("FORGE_CI_PYTHON", raising=False)
    monkeypatch.setattr(environment, "in_host_runtime", lambda: True)
    monkeypatch.setattr(environment.sys, "prefix", str(tmp_path / "host"))
    assert environment.selected_python(tmp_path) is None
    interpreter = quality_python(tmp_path)
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    (interpreter.parent.parent / "pyvenv.cfg").touch()
    assert environment.selected_python(tmp_path) == interpreter


def test_relocated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject stale creation paths even when the interpreter still exists."""
    monkeypatch.delenv("FORGE_CI_PYTHON", raising=False)
    interpreter = quality_python(tmp_path)
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    config = interpreter.parent.parent / "pyvenv.cfg"
    config.write_text("command = python -m venv /old/project/.venv-quality\n")
    with pytest.raises(ValueError, match="relocated"):
        selected_python(tmp_path)
    with pytest.raises(ValueError, match="relocated"):
        provision(tmp_path)
    config.write_text(f"command = python -m venv {interpreter.parent.parent}\n")
    assert selected_python(tmp_path) == interpreter


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("activate", 'export VIRTUAL_ENV="/old/project/.venv-quality"\n', "activation"),
        ("pytest", "#!/old/project/.venv-quality/bin/python\n", "launcher"),
    ],
)
def test_stale_environment_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, content: str, message: str
) -> None:
    """Detect stale launchers even without a recorded creation command."""
    monkeypatch.delenv("FORGE_CI_PYTHON", raising=False)
    interpreter = quality_python(tmp_path)
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    (interpreter.parent.parent / "pyvenv.cfg").touch()
    (interpreter.parent / name).write_text(content)
    with pytest.raises(ValueError, match=message):
        selected_python(tmp_path)


def test_foreign_environment_not_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing project environment must not select another project's Python."""
    from forge_ci import environment

    root = tmp_path / "consumer"
    root.mkdir()
    monkeypatch.delenv("FORGE_CI_PYTHON", raising=False)
    monkeypatch.setattr(environment.sys, "prefix", str(tmp_path / "foreign"))
    assert selected_python(root) is None


def test_incomplete_legacy_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not silently bypass an incomplete legacy project environment."""
    monkeypatch.delenv("FORGE_CI_PYTHON", raising=False)
    (tmp_path / ".venv").mkdir()
    with pytest.raises(ValueError, match="incomplete"):
        selected_python(tmp_path)
