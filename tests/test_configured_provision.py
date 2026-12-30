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


def test_tool_selection():
    from forge_ci.provision import tool_requirements
    from forge_ci_engine.incremental import VERSION

    assert tool_requirements({}, build=False) == []
    assert tool_requirements({"parallel": True, "incremental": True}, build=True) == [
        "pytest-xdist>=3.6,<4",
        f"pytest-testmon=={VERSION}",
        "build>=1.2",
    ]


def test_configured_termux_native_selection(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from forge_ci import provision

    (tmp_path / "forge-ci.toml").write_text('language="python"\n[consumer]\nextras=["radar"]')
    (tmp_path / "pyproject.toml").write_text(
        '[project.optional-dependencies]\nradar=["Pillow", "numpy"]\nother=["scipy"]'
    )
    monkeypatch.setattr(provision, "is_termux", lambda: True)
    run = Mock()
    monkeypatch.setattr(provision.subprocess, "run", run)
    provision.configured_setup(
        tmp_path,
        {"native": ["numpy"], "requirements": ["."], "termux_requirements": [".[radar]"]},
        doxygen=False,
    )
    assert run.call_args.args[0][4:] == [
        "--native",
        "numpy",
        "--native",
        "pillow",
        "--",
        ".[radar]",
    ]
