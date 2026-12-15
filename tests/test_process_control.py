"""Regression tests for owned subprocess cancellation."""

import os
import signal
import subprocess
import sys

import pytest

from forge_core.process_control import cancel_process, run_owned

pytestmark = pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX process-group validation",
)


@pytest.mark.parametrize(
    ("handler", "grace", "expected"),
    [
        ("lambda *_: sys.exit(42)", 2.0, 42),
        ("signal.SIG_IGN", 0.2, -signal.SIGKILL),
    ],
)
def test_process_cancellation(handler: str, grace: float, expected: int) -> None:
    """Interrupt cooperative processes and kill unresponsive processes."""
    script = f"""
import signal
import sys
import time

signal.signal(signal.SIGINT, {handler})
print("ready", flush=True)

while True:
    time.sleep(0.1)
"""

    with subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        start_new_session=True,
    ) as process:
        try:
            assert process.stdout is not None
            assert process.stdout.readline() == b"ready\n"

            cancel_process(process, grace=grace)

            assert process.returncode == expected
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def test_descendant_cleanup() -> None:
    """Kill descendants even when the original process exits."""
    script = """
import signal
import subprocess
import sys
import time

child = subprocess.Popen(
    [
        sys.executable,
        "-c",
        "import signal,time; "
        "signal.signal(signal.SIGINT, signal.SIG_IGN); "
        "print('child ready', flush=True); time.sleep(60)",
    ]
)
signal.signal(signal.SIGINT, lambda *_: sys.exit(42))
while True:
    time.sleep(0.1)
"""
    with subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        start_new_session=True,
    ) as process:
        try:
            assert process.stdout is not None
            assert process.stdout.readline() == b"child ready\n"
            cancel_process(process, grace=0.3)
            assert process.returncode == 42

            # The descendant inherited stdout. EOF proves that
            # it no longer holds the pipe open.
            import select

            ready, _, _ = select.select([process.stdout], [], [], 3.0)
            assert ready
            assert os.read(process.stdout.fileno(), 1) == b""
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def test_repeated_interrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Escalate immediately when cancellation is interrupted."""
    from forge_core import process_control

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import signal,time; "
                "signal.signal(signal.SIGINT, signal.SIG_IGN); "
                "print('ready', flush=True); time.sleep(60)"
            ),
        ],
        stdout=subprocess.PIPE,
        start_new_session=True,
    ) as process:
        try:
            assert process.stdout is not None
            assert process.stdout.readline() == b"ready\n"
            monkeypatch.setattr(process_control.time, "sleep", interrupt)
            cancel_process(process)
            assert process.returncode == -signal.SIGKILL
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def test_owned_runner_text_input() -> None:
    """Preserve native documentation tool input and output."""
    result = run_owned(
        [sys.executable, "-c", "print(input().upper())"],
        input="forge",
        text=True,
        stdout=subprocess.PIPE,
        check=True,
    )
    assert result.stdout == "FORGE\n"
    assert result.returncode == 0


def test_owned_runner_timeout() -> None:
    """Preserve subprocess timeout semantics."""
    with pytest.raises(subprocess.TimeoutExpired):
        run_owned(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            timeout=0.2,
        )


def test_owned_runner_exit_status() -> None:
    """Preserve native tool failure status."""
    command = [sys.executable, "-c", "raise SystemExit(7)"]
    assert run_owned(command).returncode == 7

    with pytest.raises(subprocess.CalledProcessError) as error:
        run_owned(command, check=True)

    assert error.value.returncode == 7
