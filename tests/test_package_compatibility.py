"""Platform-compatible release packaging regression tests."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

from forge_ci import python_adapter, termux_compat

ROOT = Path(__file__).resolve().parents[1]


def test_mypy_platform_commands():
    linux = python_adapter.mypy_command(android=False)
    android = python_adapter.mypy_command(android=True)
    assert linux == [sys.executable, "-m", "mypy", "--no-incremental"]
    assert android == [*linux, "--no-native-parser"]


def test_dependency_entrypoint_success(monkeypatch):
    check = Mock()
    monkeypatch.setattr(termux_compat, "check_dependencies", check)
    assert termux_compat.main() == 0
    check.assert_called_once_with([sys.executable, "-I", "-m", "pip"])


def test_dependency_entrypoint_failure(monkeypatch):
    check = Mock(side_effect=subprocess.CalledProcessError(1, ["pip", "check"]))
    monkeypatch.setattr(termux_compat, "check_dependencies", check)
    assert termux_compat.main() == 1


def test_packaging_uses_shared_compatibility():
    script = (ROOT / "development/package_candidate.sh").read_text()
    selection = script.split("options=()", 1)[1].split("esac", 1)[0]
    assert 'case "${CI:-}:${GITHUB_ACTIONS:-}" in' in selection
    assert "true:*|1:*|*:true|*:1) options+=(--no-cache-results) ;;" in selection
    assert script.count("--no-cache-results") == 1
    assert 'forge-ci validate --profile release "${options[@]}"' in script
    assert '"$work/installed/bin/python" -I -m forge_ci.termux_compat' in script
    assert '\npython -m pip install "${wheels[0]}"' not in script
    assert "python -m mypy " not in script
    assert "python -m pip check" not in script


def test_acceptance_uses_shared_dependency_verifier():
    document = (ROOT / "docs/releases/0.12.0.md").read_text()
    assert "python -m forge_ci.termux_compat" in document
