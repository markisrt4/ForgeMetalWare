"""Regression coverage for release management help."""

import pytest

from forge_release.console import options


@pytest.mark.parametrize(
    ("action", "description"),
    [
        ("release", "Start or resume one release"),
        ("candidate", "Inspect the local candidate version"),
        ("preflight", "Inspect release readiness"),
        ("prepare-release", "Run qualification and integration"),
    ],
)
def test_action_help(action: str, description: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Describe the selected action without executing release operations."""
    with pytest.raises(SystemExit) as exc:
        options([action, "--help"])
    assert exc.value.code == 0
    assert description in capsys.readouterr().out
