"""Presentation state is scoped to the release and cannot authorize work."""

import json
from io import StringIO
from unittest.mock import Mock

import pytest
from rich.console import Console

from forge_release import session_progress
from forge_release.release_status import ReleaseStatus
from forge_release.session_progress import Progress, current, stage


def test_cumulative_session_time(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Mock(return_value=12.0)
    monkeypatch.setattr(session_progress.time, "monotonic", clock)
    progress = Progress(None, 10, {"elapsed": 20})
    with progress.operation():
        stage("Discovery", "PASS")
        stage("Authorization")
    assert current.get() is None
    clock.return_value = 15
    with progress.operation():
        stage("Authorization", "PASS")
        stage("Qualification")
        result = progress.finish({"state": "pending"})
    session = json.loads(json.dumps(result))["session"]
    assert session["elapsed"] == 25
    assert [row["elapsed"] for row in session["stages"]] == [2, 3, 0]
    assert session["stages"][-1]["state"] == "WAIT"
    assert "Repeat release" in session["recommended_action"]


def test_interrupted_session_releases_owner() -> None:
    progress = Progress(None, 0, {})
    with pytest.raises(KeyboardInterrupt), progress.operation():
        stage("Publication")
        raise KeyboardInterrupt
    assert current.get() is None
    assert progress.report()["activity"] == "Publication"


@pytest.mark.parametrize("width", [32, 48, 100])
def test_session_frame(width: int) -> None:
    output = StringIO()
    console = Console(width=width, file=output, color_system=None)
    display = ReleaseStatus(console, "example/product", "a" * 40, "1.2.3")
    progress = Progress(display, 0, {})
    progress.mark("Discovery", "PASS")
    progress.mark("Integration")
    console.print(display.render())
    text = output.getvalue()
    assert "Elapsed" in text and "Integration" in text and "Discovery" in text
