"""Regression coverage for GUI display isolation."""

import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from forge_ci.gui_display import GuiConfig, display_environment


@pytest.mark.parametrize(
    "value",
    [
        None,
        {"backend": "invalid"},
        {"width": True},
        {"height": 0},
        {"depth": 12},
        {"unknown": True},
    ],
)
def test_invalid_config(value: object) -> None:
    """Reject invalid display configuration."""
    with pytest.raises(ValueError):
        GuiConfig.parse(value)


def test_defaults() -> None:
    """Use the touchscreen resolution by default."""
    assert GuiConfig.parse({}) == GuiConfig("xvfb", 1280, 720, 24)


@pytest.mark.parametrize("config", [None, GuiConfig("interactive")])
def test_passthrough(config: GuiConfig | None) -> None:
    """Preserve legacy and explicitly interactive environments."""
    original = {"DISPLAY": ":42", "WAYLAND_DISPLAY": "wayland-0"}
    with display_environment(config, original) as env:
        assert env == original


def test_none() -> None:
    """Remove inherited desktop access variables."""
    original = {
        "DISPLAY": ":42",
        "WAYLAND_DISPLAY": "wayland-0",
        "XAUTHORITY": "/host/auth",
        "XDG_RUNTIME_DIR": "/host/runtime",
    }
    with display_environment(GuiConfig("none"), original) as env:
        assert not original.keys() & env.keys()
    assert original["DISPLAY"] == ":42"


def test_missing_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail closed with actionable Termux diagnostics."""
    monkeypatch.setattr(shutil, "which", lambda *args, **kwargs: None)
    with (
        pytest.raises(OSError, match="pkg install"),
        display_environment(GuiConfig(), {}, android=True),
    ):
        pytest.fail("Unexpected desktop fallback")


@pytest.mark.skipif(
    not all(shutil.which(name) for name in ("Xvfb", "xauth", "xdpyinfo")),
    reason="Xvfb integration dependencies unavailable",
)
def test_concurrent_displays() -> None:
    """Allocate independent authenticated displays and clean them up."""
    barrier = Barrier(2, timeout=30)

    def run() -> str:
        original = dict(os.environ, DISPLAY=":65530", WAYLAND_DISPLAY="host")
        with display_environment(GuiConfig(width=640, height=480), original) as env:
            assert env["DISPLAY"] != original["DISPLAY"]
            assert "WAYLAND_DISPLAY" not in env
            output = subprocess.check_output(["xdpyinfo"], env=env, timeout=5)
            assert b"640x480" in output
            barrier.wait()
            display = env["DISPLAY"]
        result = subprocess.run(
            ["xdpyinfo"], env=env, capture_output=True, timeout=5, check=False
        )
        assert result.returncode != 0
        return display

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run)
        second = pool.submit(run)
        assert first.result() != second.result()
