"""Protect local policy, cache selection, and terminal reporting contracts."""

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from forge_ci.clipboard_session import combined_pending, session, submit
from forge_ci.consumer import main as consumer
from forge_ci.native_diagnostics import run_followed
from forge_ci.policy import module_policy
from forge_ci.python_policy import parse_python_policy
from forge_ci_engine import stage_cache
from forge_core.clipboard_progress import qualification_report
from forge_core.live_report import LiveReport
from forge_core.qualification import baseline_path


@pytest.mark.parametrize(
    ("options", "mode"),
    [
        ({}, "advisory"),
        ({"module_review": True}, "advisory"),
        ({"module_review": False}, "required"),
        ({"max_module_lines": 128}, "required"),
        ({"module_size": "required"}, "required"),
        ({"module_size": "advisory", "max_module_lines": 128}, "advisory"),
        ({"module_size": "disabled"}, "disabled"),
    ],
)
def test_module_modes(tmp_path: Path, options: dict[str, Any], mode: str) -> None:
    """Route each policy to the existing validator without changing complexity."""
    (tmp_path / "pyproject.toml").touch()
    quality = {"module_root": ".", "max_complexity": 8, **options}
    settings = {"schema_version": 1, "language": "python", "quality": quality}
    result = parse_python_policy(tmp_path, settings, argparse.ArgumentParser())
    assert module_policy(quality)[0] == mode
    assert "C901" in result.size[-1]
    commands = [command for command in result.size if "forge_ci.module_size" in command]
    if mode == "disabled":
        assert not commands
    else:
        (command,) = commands
        assert ("--advisory" in command) == (mode == "advisory")
        assert command[command.index("--max-lines") + 1] == str(
            options.get("max_module_lines", 500)
        )


def test_cache_receipt_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing only the receipt selection invalidates the cache independently of metadata."""
    prefix = tmp_path / "quality"
    prefix.mkdir()
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(stage_cache, "fingerprint", lambda root: "same")
    monkeypatch.setattr(stage_cache, "snapshot", lambda root: {})
    cache = stage_cache.StageCache(tmp_path, {})
    receipt = baseline_path(tmp_path, prefix)
    receipt.write_text("same\n[]\n")
    base = cache.key(["pytest"], 0)
    receipt.write_text('same\n["dev"]\n')
    dev = cache.key(["pytest"], 0)
    assert base and dev and base != dev
    receipt.write_text("same\n{}\n")
    assert cache.key(["pytest"], 0) is None


def test_locked_workflow_mode(tmp_path: Path) -> None:
    """Generated workflows have stable nonexecutable permissions under private umasks."""
    (tmp_path / "forge-ci.toml").write_text('schema_version=1\nlanguage="python"\n')
    pin = ["--version", "0.12.7", "--distribution", "org/dist", "--manifest-sha256", "a" * 64]
    previous = os.umask(0o077)
    try:
        assert consumer(tmp_path, ["sync", "--locked", *pin]) == 0
    finally:
        os.umask(previous)
    workflow = tmp_path / ".github/workflows/forge-quality.yml"
    assert workflow.stat().st_mode & 0o777 == 0o644
    assert consumer(tmp_path, ["audit", "--locked", *pin]) == 0


def test_plain_protocol(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Follow the child protocol without printing its JSON records."""
    monkeypatch.delenv("FORGE_DEBUG_PROGRESS", raising=False)
    monkeypatch.delenv("FORGE_STAGE_STREAM", raising=False)
    renderer = LiveReport(plain=True)

    def child(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        kwargs["stdout"].write(b'\x1eFORGE_TEST [2, 4, 0, "test_a"]\nactual output\n')
        return subprocess.CompletedProcess(command, 0)

    with (tmp_path / "child.log").open("w+b") as log:
        run_followed(log, renderer, child, ["child"], env={"FORGE_STAGE_STREAM": "1"})
    assert renderer.pytest_percent == 50
    assert capsys.readouterr().out == "actual output\n"


def test_qualification_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep all failing bodies ahead of long correction reports."""
    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "failures")
    report = qualification_report(
        b'FORGE_STAGE ["lint","RUN",0]\n'
        + b"correction noise\n" * 2000
        + b'FORGE_STAGE ["lint","WARN",1]\n'
        b'FORGE_STAGE ["pytest","RUN",0]\nAssertionError: example\n'
        b'FORGE_STAGE ["pytest","FAIL",1]\n'
        b'FORGE_STAGE ["build","RUN",0]\nImportError: packaging\n'
        b'FORGE_STAGE ["build","FAIL",1]\nDiagnostic log: /tmp/quality.log\n'
    )
    with session():
        submit(b"candidate noise\n" * 2000, lambda data: True)
        submit(report, lambda data: True)
        payload = combined_pending(b"retained", qualification_failed=True)
    assert b"noise" not in payload
    assert b"AssertionError: example" in payload and b"ImportError: packaging" in payload
    assert b"/tmp/quality.log" in payload


def test_fragmented_plain_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep split internal messages private, including when surrounded by real output."""
    monkeypatch.delenv("FORGE_DEBUG_PROGRESS", raising=False)
    monkeypatch.delenv("FORGE_STAGE_STREAM", raising=False)
    renderer = LiveReport(plain=True)
    assert renderer.plain_output(b"start\n\x1eFOR") == b"start\n"
    assert renderer.plain_output(b'GE_TEST [1, 2, 0, "case"]\nend\n') == b"end\n"
    assert renderer.pytest_percent == 50
    monkeypatch.setenv("FORGE_DEBUG_PROGRESS", "1")
    raw = b'\x1eFORGE_TEST [1, 2, 0, "case"]\n'
    assert renderer.plain_output(raw) == raw


def test_strict_size_disabled(tmp_path: Path) -> None:
    """Allow an explicit opt-out without changing other mandatory stages."""
    from forge_ci.consumer_policy import defaults

    settings = defaults("python", "library", ["."], [], ".", [])
    settings["quality"]["module_size"] = "disabled"
    (tmp_path / "pyproject.toml").touch()
    settings.pop("scope")
    policy = parse_python_policy(tmp_path, settings, argparse.ArgumentParser())
    assert not policy.size
    assert policy.stages == ["check", "types", "docs", "test", "build"]
    settings["quality"]["stages"].remove("types")
    with pytest.raises(SystemExit):
        parse_python_policy(tmp_path, settings, argparse.ArgumentParser())
