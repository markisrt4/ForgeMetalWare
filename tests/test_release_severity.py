"""Release severity is limited to completed style checks."""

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
