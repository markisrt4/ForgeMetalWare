"""Regression tests for recent terminal activity buffering."""

from io import StringIO

import pytest
from rich.console import Console

from forge_core import theme
from forge_core.live_report import LiveReport, StageEvent, display_stage


def test_fragmented_progress() -> None:
    """Keep individual pytest dots on the same logical line."""
    report = LiveReport(plain=True)
    report.capture_activity(b"tests/test_example.py ")
    for _ in range(10):
        report.capture_activity(b".")
    assert report.recent_lines() == ["tests/test_example.py .........."]
    report.capture_activity(b" [100%]\nnext")
    assert report.recent_lines() == [
        "tests/test_example.py .......... [100%]",
        "next",
    ]


def test_fragmented_unicode() -> None:
    """Decode multibyte characters split across reads."""
    report = LiveReport(plain=True)
    encoded = "✓".encode()
    report.capture_activity(encoded[:1])
    report.capture_activity(encoded[1:])
    assert report.recent_lines() == ["✓"]


def test_activity_bounds() -> None:
    """Limit the displayed lines and length of unfinished output."""
    report = LiveReport(plain=True)
    report.capture_activity(b"one\ntwo\nthree\nfour\nfive\n")
    assert report.recent_lines() == ["one", "two", "three", "four", "five"]
    report.capture_activity(b"x" * 1000)
    assert report.recent_lines()[-1] == "x" * 160


def test_pytest_activity_failure_is_sticky() -> None:
    """Keep passing activity green and retain a failure until the next stage."""
    report = LiveReport(plain=True)
    report.capture_activity(b"+ python -m pytest -q\n")
    report.capture_activity(b"tests/test_example.py ...")
    assert report.activity_style() == theme.SUCCESS
    report.capture_activity(b"F")
    assert report.activity_style() == theme.ERROR
    report.capture_activity(b"\n.....\n.....\n.....\n.....\n")
    assert report.activity_style() == theme.ERROR


@pytest.mark.parametrize("width", [48, 100])
def test_dashboard_height_stays_constant(width: int) -> None:
    """Keep output and test progress from changing the rendered height."""
    report = LiveReport(plain=True, stages=["Pytest", "Mypy strict"])
    stream = StringIO()
    console = Console(file=stream, width=width, color_system=None)

    def height() -> int:
        stream.seek(0)
        stream.truncate()
        console.print(report.dashboard())
        return len(stream.getvalue().splitlines())

    initial = height()
    report.stage(StageEvent("Pytest", "RUN"))
    report.capture_activity(b"+ python -m pytest\n")
    report.capture_activity(b"x" * 150 + b"\n..... [ 50%]\n")
    assert height() == initial
    report.advanced = True
    assert height() == initial


def test_stage_labels_preserve_technical_identity() -> None:
    """Translate presentation only, leaving unknown stages unchanged."""
    assert display_stage("Pytest", False) == "Automated tests"
    assert display_stage("Pytest", True) == "Pytest"
    assert display_stage("Custom stage", False) == "Custom stage"


def test_display_key_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Toggle display mode without changing stage identities."""
    report = LiveReport(plain=True, stages=["Pytest"])
    report.advanced = False
    report.input_fd = 10
    monkeypatch.setattr("forge_core.live_report.select.select", lambda *_: ([10], [], []))
    monkeypatch.setattr("forge_core.live_report.os.read", lambda *_: b"a")
    report.poll_keys()
    assert report.advanced
    assert report.events[0].name == "Pytest"
    report.poll_keys()
    assert not report.advanced


def test_mobile_header_keeps_progress_visible() -> None:
    from types import SimpleNamespace

    stream = StringIO()
    console = Console(file=stream, width=40, color_system=None)
    report = LiveReport(plain=True, stages=["pytest", "mypy"], title="project" * 12)
    report.stage(StageEvent("pytest", "CACHED PASS"))
    report.live = SimpleNamespace(console=console)
    console.print(report.dashboard())
    assert "1/2  50%" in stream.getvalue()
    assert "1 CACHED" in stream.getvalue()


def test_output_bursts_wait_for_scheduled_refresh() -> None:
    """Keep progress parsing independent of rendering frequency."""
    from unittest.mock import Mock

    report = LiveReport(plain=True, stages=["pytest"])
    report.live = Mock()
    report.output(b"+ python -m pytest\n")
    for _ in range(60):
        report.output(b".")
    report.output(b" [ 38%]\n")
    assert report.pytest_percent == 38
    report.live.refresh.assert_not_called()
    report.cancel()
    report.live.refresh.assert_called_once_with()


def test_dashboard_rotation_preserves_progress() -> None:
    """Fit landscape and portrait screens without losing the test percentage."""
    from types import SimpleNamespace

    report = LiveReport(plain=True, stages=["pytest"])
    report.stage(StageEvent("pytest", "RUN"))
    report.capture_activity(b"+ python -m pytest\n... [ 48%]\n")
    for width, height in [(40, 24), (92, 9), (92, 24), (40, 24)]:
        stream = StringIO()
        console = Console(file=stream, width=width, height=height, color_system=None)
        report.live = SimpleNamespace(console=console)
        console.print(report.dashboard())
        assert "48%" in stream.getvalue()
        assert len(stream.getvalue().splitlines()) < height


@pytest.mark.parametrize(
    ("line", "operation", "dependency"),
    [
        ("Collecting attrs>=23", "Resolving", "attrs>=23"),
        ("Downloading attrs.whl (42 kB)", "Downloading", "attrs.whl"),
        ("Building wheel for attrs (pyproject.toml)", "Compiling", "attrs"),
        ("Installing collected packages: attrs, rich", "Installing", "attrs, rich"),
        ("Verifying attrs", "Verifying", "attrs"),
    ],
)
def test_provision_activity(line: str, operation: str, dependency: str) -> None:
    """Recognize fragmented installer output without inferring cache misses."""
    report = LiveReport(plain=True, provisioning=True)
    report.stage(StageEvent("pip", "RUN"))
    report.capture_activity(line[:4].encode())
    report.capture_activity(line[4:].encode() + b"\n")
    task = report.provision
    assert task is not None
    assert (task.operation, task.dependency) == (operation, dependency)
    assert task.hits == task.misses == 0


def test_provision_dashboard() -> None:
    """Keep observed cache events and compiler diagnostics visible during output bursts."""
    from unittest.mock import patch

    with patch("forge_core.live_report.time.monotonic", return_value=10) as clock:
        report = LiveReport(plain=True, provisioning=True)
        report.stage(StageEvent("pip", "RUN"))
        report.capture_activity(b"Using cached attrs.whl\r")
        report.capture_activity(b"\nCache miss: native\n")
        clock.return_value = 13
        report.capture_activity(b"Building wheel for native\n")
        report.capture_activity(b"foo.c:3: fatal error: missing.h\n" + b"more output\n" * 8)
        clock.return_value = 17
        stream = StringIO()
        Console(file=stream, width=60, color_system=None).print(report.dashboard())
        text = stream.getvalue()
        assert "Compiling native" in text
        assert "Operation 4.0s | Total 7.0s" in text
        assert "Cache hits 1 | misses 1" in text
        assert "missing.h" in text and "more output" in text
        assert "%" not in text
        report.stage(StageEvent("pip", "FAIL"))
        report.stage(StageEvent("Tool preflight", "RUN"))
        assert report.provision is not None
        assert report.provision.operation == "Verifying"
        assert not report.provision.failure and not report.provision.dependency


def test_provision_clocks_and_stage_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Distinguish stage time, repeated operation output and whole-run time."""
    now = 0.0
    monkeypatch.setattr("forge_core.live_report.time.monotonic", lambda: now)
    report = LiveReport(plain=True, provisioning=True)
    now = 2.0
    report.stage(StageEvent("pip", "RUN"))
    now = 5.0
    report.capture_activity(b"Installing collected packages: attrs, rich\n")
    now = 7.0
    report.capture_activity(b"Installing collected packages: attrs, rich\n")
    report.stage(StageEvent("pip", "PASS"))
    now = 9.0
    stream = StringIO()
    Console(file=stream, width=80, color_system=None).print(report.dashboard())
    assert "Stage 5.0s | pip" in stream.getvalue()
    assert "Operation 2.0s | Total 9.0s" in stream.getvalue()
    assert report.events[0].elapsed == 5.0
    report.stage(StageEvent("Tool preflight", "RUN"))
    assert report.provision and report.provision.started == now
    assert not report.recent_lines()


def test_provision_counts_only_cache_events() -> None:
    """Ignore statistics, repeated redraws, downloads and already installed packages."""
    report = LiveReport(plain=True, provisioning=True)
    report.stage(StageEvent("pip", "RUN"))
    report.capture_activity(b"Cache hit rate 85%\nCache miss count 12\nDownloading a.whl\n")
    report.capture_activity(b"Requirement already satisfied: b\nUsing ca")
    report.capture_activity(b"ched a.whl\rUsing cached a.whl\r\nCache miss: b\r")
    report.capture_activity(b"\nCache hit: c")
    report.stage(StageEvent("pip", "PASS"))
    assert report.provision
    assert (report.provision.hits, report.provision.misses) == (2, 1)


def test_provision_start_interrupt_restores_display(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop a partially started Rich session even before the caller owns it."""
    from unittest.mock import Mock

    monkeypatch.delenv("FORGE_TERMINAL_OWNER", raising=False)
    monkeypatch.delenv("FORGE_STAGE_STREAM", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    live = Mock()
    live.start.side_effect = KeyboardInterrupt
    monkeypatch.setattr("rich.live.Live", Mock(return_value=live))
    with pytest.raises(KeyboardInterrupt):
        LiveReport(provisioning=True)
    live.stop.assert_called_once_with()


def test_owner_restored_after_failed_render(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nested provisioning and revalidation share one terminal until teardown."""
    from unittest.mock import Mock

    from forge_core.live_report import active_report

    owner = LiveReport(plain=True, title="project | validate")
    live = Mock()
    owner.live = live
    token = active_report.set(owner)
    try:
        nested = LiveReport(provisioning=True)
        nested.stage(StageEvent("pip", "RUN"))
        nested.output(b"installing\n")
        nested.stage(StageEvent("pip", "PASS"))
        nested.close()
        live.stop.assert_not_called()
        owner.phase("Revalidation")
        owner.stage(StageEvent("pip", "RUN"))
        owner.stage(StageEvent("pip", "PASS"))
        assert owner.title == "project | Revalidation"
        assert [event.name for event in owner.events] == ["pip"]
        monkeypatch.setattr(owner, "dashboard", Mock(side_effect=ValueError("bad render")))
    finally:
        active_report.reset(token)
        owner.close()
    live.stop.assert_called_once_with()
    assert owner.live is None


def test_nested_clocks_and_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze wall time and independent intervals after cancellation and retry."""
    now = 1.0
    monkeypatch.setattr("forge_core.live_report.time.monotonic", lambda: now)
    report = LiveReport(plain=True)
    report.stage(StageEvent("outer", "RUN"))
    now = 3.0
    report.stage(StageEvent("inner", "RUN"))
    now = 4.0
    report.cancel()
    report.stage(StageEvent("inner", "CANCELLED"))
    assert not report.cancelling
    assert report.events[-1].elapsed == 1
    report.phase("Revalidation")
    report.stage(StageEvent("inner", "RUN"))
    now = 6.0
    report.stage(StageEvent("inner", "PASS"))
    report.stage(StageEvent("outer", "PASS"))
    report.close()
    now = 10.0
    assert report.duration() == 5
    assert report.events == [StageEvent("outer", "PASS", 5), StageEvent("inner", "PASS", 2)]


def test_worker_observations_are_stage_local() -> None:
    """Distinguish a build allocation from measured work and preserve resource samples."""
    report = LiveReport(plain=True)
    report.stage(StageEvent("Native matrix", "RUN"))
    report.capture_activity(b"Native build requested=auto configured=default allocated=4\n")
    assert report.work.total is None and not report.work.active
    report.capture_activity(b"[2/8] Building CXX object ")
    report.capture_activity(b"widget.o\n")
    assert report.work.done == 2 and report.work.total == 8
    assert "widget.o" in report.work.last
    report.stage(StageEvent("Native matrix", "PASS"))
    report.stage(StageEvent("pytest", "RUN"))
    assert not report.work.last
    report.passive = True
    report.performance('Forge live {"tree_cpu_percent":75}')
    report.performance('Forge live {"work":["gw2 passed test_widget.py"]}')
    assert report.performance_latest["tree_cpu_percent"] == 75
    assert report.work.lines(1) == ["gw2 passed test_widget.py"]
    report.stage(StageEvent("pytest", "FAIL"))
    assert not report.work.lines(2)


def test_analysis_assignment_and_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    from forge_ci.aggregate import validation_summary
    from forge_core.work_activity import WorkActivity

    monkeypatch.delenv("FORGE_TERMINAL_OWNER", raising=False)
    work = WorkActivity()
    work.begin("analysis", 2, 3)
    work.assignment("unit.cpp")
    assert "unit.cpp" in work.lines(0)[-1]
    work.assignment(None)
    assert work.done == 1 and not work.active
    text = validation_summary(
        [("native", "CANCELLED", 2, 130)],
        130,
        elapsed=4,
        observations=[{"stage": "analysis", "hits": 2, "misses": 1, "bypassed": 0}],
    )
    assert "Total elapsed: 4.00s" in text and "hits=2" in text
    assert "Overall result: CANCELLED" in text


def test_terminal_fallback_without_rich(monkeypatch: pytest.MonkeyPatch) -> None:
    from forge_core import terminal

    monkeypatch.setattr(terminal, "interactive", False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    assert not terminal.enabled()


def test_live_session_restores_after_start_failure() -> None:
    from unittest.mock import Mock

    from forge_core.lifecycle import live_session

    live = Mock()
    live.start.side_effect = OSError("terminal disconnected")
    with pytest.raises(ValueError, match="execution"), live_session(live) as view:
        assert view is None
        raise ValueError("execution")
    live.stop.assert_called_once_with()


def test_nested_stage_restores_parent_work() -> None:
    report = LiveReport(plain=True)
    report.stage(StageEvent("outer", "RUN"))
    report.work.begin("build", 3)
    report.capture_activity(b"[1/4] Building CXX object parent.o\n")
    report.stage(StageEvent("inner", "RUN"))
    report.capture_activity(b'Forge live {"work": ["gw1 passed test_child"]}\n')
    assert report.work.lines(0) == ["gw1 passed test_child"]
    report.stage(StageEvent("inner", "PASS"))
    assert report.work.done == 1 and report.work.total == 4
    assert "parent.o" in report.work.last


def test_indeterminate_progress_and_repeated_completion() -> None:
    from forge_core.lifecycle import Timeline, stage_progress

    clock = Timeline()
    clock.transition(StageEvent("compile", "RUN"), 1)
    clock.transition(StageEvent("compile", "PASS"), 3)
    assert clock.transition(StageEvent("compile", "PASS"), 9).elapsed == 2
    assert stage_progress(["PASS", "RUN", "WAIT", "unknown", "CANCELLED"]) == {
        "completed": 2,
        "total": 5,
    }


def test_dashboard_start_failure_streams_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from forge_core import terminal
    from forge_core.live_report import terminal_stream

    monkeypatch.delenv("FORGE_TERMINAL_OWNER", raising=False)
    live = Mock()
    live.start.side_effect = OSError("disconnected")
    monkeypatch.setattr(terminal, "Live", Mock(return_value=live))
    with terminal.dashboard("Validation") as view:
        assert view is None
        assert not terminal.enabled()
        assert not terminal_stream.get()
        assert LiveReport().live is None
    live.stop.assert_called_once_with()


@pytest.mark.parametrize("width", [40, 100])
def test_worker_output_below_telemetry(width: int) -> None:
    from types import SimpleNamespace

    stream = StringIO()
    console = Console(file=stream, width=width, height=26, color_system=None)
    report = LiveReport(plain=True, stages=["pytest"], passive=True)
    report.stage(StageEvent("pytest", "RUN"))
    report.live = SimpleNamespace(console=console)
    report.performance('Forge live {"tree_cpu_percent":42}')
    for event in ("gw0 passed old", "gw1 passed second", "gw0 passed latest"):
        report.performance('Forge live {"work":["' + event + '"]}')
    console.print(report.dashboard())
    header, output = stream.getvalue().split("Recent activity")
    assert "CPU" in header and "gw0" not in header
    assert "gw1 passed second" in output and "gw0 passed latest" in output
    assert "old" not in output and "Waiting for output" not in output
