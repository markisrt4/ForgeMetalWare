"""Validate declarative provisioning without executing installation commands."""

import pytest

from forge_ci.provision import configured_arguments


def test_platform_requirements() -> None:
    """Keep native constraints and platform-specific extras."""
    settings = {
        "constraints": "requirements/quality-constraints.txt",
        "native": ["numpy"],
        "requirements": ["--upgrade", "-e", ".[dev,quality]"],
        "termux_requirements": ["--upgrade", "-e", ".[dev,quality-termux]"],
        "checkout_import": "musicforge",
    }
    assert configured_arguments(settings, termux=False) == [
        "--constraints",
        "requirements/quality-constraints.txt",
        "--native",
        "numpy",
        "--",
        "--upgrade",
        "-e",
        ".[dev,quality]",
    ]
    assert configured_arguments(settings, termux=True)[-1] == ".[dev,quality-termux]"


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"requirements": ["."], "constraints": "../outside"},
        {"requirements": ["."], "native": ["unknown"]},
        {"requirements": ["."], "checkout_import": "invalid;code"},
        {"requirements": ["."], "termux_requirements": []},
    ],
)
def test_invalid_settings(settings: object) -> None:
    """Reject malformed declarations before provisioning."""
    with pytest.raises(ValueError):
        configured_arguments(settings, termux=False)
