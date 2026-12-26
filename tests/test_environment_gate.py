"""Regression coverage for mandatory environment qualification."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci import environment_health
from forge_ci.environment import quality_python, verify_interpreter


@pytest.mark.parametrize("base_abi", ["abi", "different"])
def test_interpreter_abi(tmp_path: Path, base_abi: str) -> None:
    """Reject incompatible base interpreters before quality execution."""
    interpreter = quality_python(tmp_path)
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    prefix = interpreter.parent.parent
    (prefix / "pyvenv.cfg").touch()
    probe = [str(prefix), "/base", "/base/bin/python", [3, 14], "abi"]
    results = [
        subprocess.CompletedProcess([], 0, json.dumps(probe), ""),
        subprocess.CompletedProcess([], 0, json.dumps([[3, 14], base_abi]), ""),
    ]
    with patch("forge_ci.environment.subprocess.run", side_effect=results):
        if base_abi == "abi":
            verify_interpreter(interpreter)
        else:
            with pytest.raises(ValueError, match="ABI mismatch"):
                verify_interpreter(interpreter)


def test_interpreter_import_failure(tmp_path: Path) -> None:
    """Reject an interpreter that cannot import the installed engine."""
    result = subprocess.CompletedProcess([], 1, "", "ImportError")
    with (
        patch("forge_ci.environment.subprocess.run", return_value=result),
        pytest.raises(ValueError, match="imports failed"),
    ):
        verify_interpreter(quality_python(tmp_path))


def test_baseline_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Require explicit recording and reject subsequent fingerprint drift."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(environment_health, "host_readiness", lambda: 0)
    monkeypatch.setattr(environment_health, "verify_checkout_version", lambda root: 0)
    monkeypatch.setattr(environment_health, "tool_versions", dict)
    monkeypatch.setattr(environment_health, "fingerprint", lambda root, tools: "original")
    monkeypatch.setattr(sys, "argv", ["environment_health", "--require-baseline"])
    assert environment_health.main() == 1
    monkeypatch.setattr(sys, "argv", ["environment_health", "--record"])
    assert environment_health.main() == 0
    monkeypatch.setattr(sys, "argv", ["environment_health", "--require-baseline"])
    assert environment_health.main() == 0
    monkeypatch.setattr(environment_health, "fingerprint", lambda root, tools: "changed")
    assert environment_health.main() == 1
    monkeypatch.setattr(sys, "argv", ["environment_health"])
    assert environment_health.main() == 0
