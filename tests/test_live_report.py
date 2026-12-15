"""Regression tests for recent terminal activity buffering."""

from forge_core.live_report import LiveReport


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
    assert report.recent_lines() == ["two", "three", "four", "five"]
    report.capture_activity(b"x" * 1000)
    assert report.recent_lines()[-1] == "x" * 160


def test_pytest_activity_failure_is_sticky() -> None:
    """Keep passing activity green and retain a failure until the next stage."""
    report = LiveReport(plain=True)
    report.capture_activity(b"+ python -m pytest -q\n")
    report.capture_activity(b"tests/test_example.py ...")
    assert report.activity_style() == "green"
    report.capture_activity(b"F")
    assert report.activity_style() == "red"
    report.capture_activity(b"\n.....\n.....\n.....\n.....\n")
    assert report.activity_style() == "red"
