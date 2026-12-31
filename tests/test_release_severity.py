"""Release severity is limited to completed style checks."""

import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_ci.aggregate import stage_outcome
from forge_ci.policy import effective_severity, warning_codes


@pytest.mark.parametrize("profile", ["release", "full"])
def test_strict_style(profile: str) -> None:
    config = {"severity": {"formatting": "error", "lint": "error", "naming": "error"}}
    warnings = warning_codes(effective_severity(config, profile))
    expected = "WARN" if profile == "release" else "FAIL"
    for command in (["ruff", "format", "--check", "."], ["ruff", "check", "."]):
        assert stage_outcome(command, 1, warnings=warnings) == expected
        for code in (2, 130, -9):
            assert stage_outcome(command, code, warnings=warnings) == "FAIL"
    assert stage_outcome(["ruff", "check", "--select", "E9"], 1, warnings=warnings) == "FAIL"
    assert stage_outcome(["python", "-m", "mypy"], 1, warnings=warnings) == "FAIL"


def test_legacy_formatting() -> None:
    config = {"quality": {"formatting": "disabled"}}
    assert effective_severity(config, "full")["formatting"] == "disabled"
    assert effective_severity(config, "release")["formatting"] == "warning"
    with pytest.raises(ValueError):
        effective_severity({"severity": {"security": "warning"}}, "release")


@pytest.mark.parametrize(
    ("branch", "codes", "expected"),
    [
        ("release/1", (1, 0, 1), 0),
        ("release/1", (1, 1, 0), 1),
        ("release/1", (0, 0, 2), 1),
        ("feature/test", (1, 0, 1), 1),
    ],
)
def test_hosted_ruff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    branch: str,
    codes: tuple[int, int, int],
    expected: int,
) -> None:
    """Exercise hosted severity without invoking an external checker."""
    script = Path(__file__).resolve().parents[1] / "scripts/quality_policy.py"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TARGET_BRANCH", branch)
    monkeypatch.setattr(sys, "argv", [str(script), "ruff", "/trusted/ruff"])
    monkeypatch.setattr(sys, "path", sys.path.copy())
    (tmp_path / "forge-ci.toml").write_text('[severity]\nlint = "error"\nformatting = "error"\n')
    runner = Mock(side_effect=[subprocess.CompletedProcess([], code) for code in codes])
    monkeypatch.setattr(subprocess, "run", runner)
    assert runpy.run_path(str(script))["main"]() == expected
    assert "--isolated" in runner.call_args_list[1].args[0]
    assert "--check" in runner.call_args_list[2].args[0]
