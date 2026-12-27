"""Exercise isolated pip ownership and network decisions without installing packages."""

import subprocess
import sys
from importlib import metadata, util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from forge_ci import pip_maintenance as policy
from forge_ci.environment import activated_environment


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build a private pip layout, including real distribution metadata."""
    prefix = tmp_path / "quality"
    package = prefix / "lib/pip/__init__.py"
    package.parent.mkdir(parents=True)
    package.touch()
    (prefix / "pyvenv.cfg").touch()
    info = prefix / "lib/pip-24.dist-info"
    info.mkdir()
    (info / "INSTALLER").write_text("pip\n")
    (info / "METADATA").write_text("Name: pip\nVersion: 24\n")
    (info / "RECORD").write_text("pip/__init__.py,,\npip-24.dist-info/METADATA,,\n")
    dist = metadata.PathDistribution(info)
    monkeypatch.setattr(
        policy,
        "sys",
        SimpleNamespace(
            stderr=sys.stderr,
            prefix=str(prefix),
            base_prefix="/system",
            executable=str(prefix / "bin/python"),
        ),
    )
    monkeypatch.setattr(metadata, "distribution", lambda name: dist)
    monkeypatch.setattr(util, "find_spec", lambda name: SimpleNamespace(origin=str(package)))
    monkeypatch.setattr(policy, "is_termux", lambda: False)
    monkeypatch.setenv("FORGE_CI_PIP_MODE", "auto")
    return prefix


@pytest.mark.parametrize("termux", [False, True])
def test_upgrade_and_repeat(
    isolated: Path,
    monkeypatch: pytest.MonkeyPatch,
    termux: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An independent pip upgrades once, then waits for explicit updates."""
    monkeypatch.setattr(policy, "is_termux", lambda: termux)
    query = Mock(
        return_value=subprocess.CompletedProcess(
            [], 1, "", f"dpkg-query: no path found matching pattern {isolated}/*\n"
        )
    )
    monkeypatch.setattr(subprocess, "run", query)
    install = Mock(return_value=0)
    monkeypatch.setattr(subprocess, "call", install)
    assert policy.maintain() == 0
    assert policy.maintain() == 0
    install.assert_called_once()
    command = install.call_args.args[0]
    assert command[0] == str(isolated / "bin/python")
    assert command[-2:] == ["--upgrade", "pip"]
    assert install.call_args.kwargs["env"]["PIP_DISABLE_PIP_VERSION_CHECK"] == "1"
    assert query.called == termux
    assert "unchanged provisioning" in capsys.readouterr().out
    monkeypatch.setenv("FORGE_CI_PIP_MODE", "update")
    monkeypatch.setattr(metadata, "version", lambda name: "25")
    assert policy.maintain() == 0
    assert install.call_count == 2
    assert "pip 25 | upgraded from 24" in capsys.readouterr().out


@pytest.mark.parametrize(
    "reason", ["managed", "unknown", "symlink", "foreign-record", "missing-installer", "system"]
)
def test_protected_pip(
    isolated: Path, reason: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No uncertain Termux installation may be upgraded, even on request."""
    monkeypatch.setenv("FORGE_CI_PIP_MODE", "update")
    monkeypatch.setattr(policy, "is_termux", lambda: True)
    info = isolated / "lib/pip-24.dist-info"
    if reason == "symlink":
        path = isolated / "lib/pip/__init__.py"
        path.rename(isolated.parent / "external")
        path.symlink_to(isolated.parent / "external")
    elif reason == "foreign-record":
        (info / "RECORD").write_text("../../system/pip,,\n")
    elif reason == "missing-installer":
        (info / "INSTALLER").unlink()
    elif reason == "system":
        monkeypatch.setattr("forge_ci.pip_maintenance.sys.base_prefix", str(isolated))
    result = (
        subprocess.CompletedProcess([], 0, "python-pip: managed", "")
        if reason == "managed"
        else subprocess.CompletedProcess([], 1, "", "database unavailable")
    )
    monkeypatch.setattr(subprocess, "run", Mock(return_value=result))
    install = Mock()
    monkeypatch.setattr(subprocess, "call", install)
    assert policy.maintain() == 0
    install.assert_not_called()
    assert "pip 24 | upgrade skipped" in capsys.readouterr().out


def test_environment(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PIP_DISABLE_PIP_VERSION_CHECK", "0")
    assert activated_environment(isolated / "bin/python")["PIP_DISABLE_PIP_VERSION_CHECK"] == "1"


def test_failed_upgrade_is_not_cached(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Preserve the pip exit code and retry on the next bootstrap."""
    install = Mock(side_effect=[7, 0])
    monkeypatch.setattr(subprocess, "call", install)
    assert policy.maintain() == 7
    assert not (isolated / ".forge-pip-version").exists()
    assert policy.maintain() == 0
    assert install.call_count == 2


def test_missing_package_manager(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing Termux ownership information is not permission to upgrade."""
    monkeypatch.setattr(policy, "is_termux", lambda: True)
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=FileNotFoundError))
    install = Mock()
    monkeypatch.setattr(subprocess, "call", install)
    assert policy.maintain() == 0
    install.assert_not_called()
