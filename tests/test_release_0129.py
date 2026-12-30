"""Regression coverage for terminal ownership and release recovery."""

import argparse
import os
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.terminal import enabled, tail
from forge_release import console, evidence, publication
from forge_release.operations import ApprovalRequired, approval

SHA = "a" * 40
REPO = "example/platform"


def test_transcript_view_is_literal_and_lossless(tmp_path: Path) -> None:
    log = tmp_path / "stage.log"
    data = b"old\nFORGE_STAGE [1,2,3]\n\x1b[2J[bold]output\rnext\n"
    log.write_bytes(data)
    assert tail(log, 2) == ["[bold]output", "next"]
    assert log.read_bytes() == data


def test_nested_owner_disables_display(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FORGE_TERMINAL_OWNER", str(os.getpid()))
    assert not enabled()


def test_release_token_binds_target() -> None:
    args = argparse.Namespace(action="release", repository=REPO, approve=None)
    plan = {
        "source": "candidate",
        "revision": SHA,
        "target": "main",
        "target_revision": "b" * 40,
        "publish": True,
        "version": "0.12.9",
        "qualification": ["quality.yml"],
    }
    with pytest.raises(ApprovalRequired) as challenge:
        approval(args, plan)
    assert "Synchronize consumer pins" in challenge.value.plan
    args.approve = challenge.value.token
    assert approval(args, plan) == args.approve
    with pytest.raises(ApprovalRequired):
        approval(args, dict(plan, target_revision="c" * 40))


@pytest.mark.parametrize("reply,expected", [("y", 0), ("", 1)])
def test_one_command_confirmation(
    monkeypatch: pytest.MonkeyPatch, reply: str, expected: int
) -> None:
    calls: list[str | None] = []

    def execute(args: argparse.Namespace) -> dict[str, str]:
        calls.append(args.approve)
        approval(args, {"revision": SHA})
        return {"state": "verified"}

    monkeypatch.setattr(console, "execute", execute)
    monkeypatch.setattr("forge_core.terminal.enabled", lambda: True)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: reply)
    assert console.console(["release", "--repository", REPO]) == expected
    assert len(calls) == (2 if reply else 1)


def test_failed_revalidation_keeps_prior_record(monkeypatch: pytest.MonkeyPatch) -> None:
    record = Mock()
    monkeypatch.setattr(evidence, "record", record)
    monkeypatch.setattr(evidence, "checkout", lambda _: SHA)
    monkeypatch.setattr(evidence, "binding", lambda *_: {})
    assert evidence.qualify(Path.cwd(), REPO, lambda: 7, force=True) == 7
    assert all(call.args[0] == "validation-attempt" for call in record.call_args_list)
    assert record.call_args.args[2]["state"] == "failed"


def test_tag_recovery_never_dispatches(monkeypatch: pytest.MonkeyPatch) -> None:
    db = sqlite3.connect(":memory:")
    store = SQLiteExecutionStore(db)
    key = ExecutionKey("hosted-release", 1, 2, "0.12.9", "publish", SHA)
    token, _ = store.reserve(key)
    provider = Mock(repository=REPO)
    provider.identity.return_value = {"id": 2, "owner": {"id": 1}}
    provider.revision.return_value = SHA
    run = {
        "id": 42,
        "repository": {"id": 2},
        "head_repository": {"id": 2},
        "path": ".github/workflows/package-release.yml",
        "event": "workflow_dispatch",
        "head_sha": SHA,
        "head_branch": "main",
        "display_title": f"Forge release / {token}",
    }
    provider.runs.return_value = [run]
    provider.run.return_value = run
    monkeypatch.setattr(publication, "database", lambda: db)
    monkeypatch.setattr(publication, "monitor", Mock(return_value={"state": "pending"}))
    monkeypatch.setattr(publication, "record", Mock())
    result = publication.observe_publication(provider, SHA, "0.12.9", 30, True)
    assert (result["run_id"], result["request"]) == (42, token)
    provider.dispatch.assert_not_called()


def test_changed_tag_rejected() -> None:
    provider = Mock()
    provider.revision.return_value = "b" * 40
    with pytest.raises(ValueError, match="differs"):
        publication.observe_publication(provider, SHA, "0.12.9", 30, True)
    provider.dispatch.assert_not_called()


def test_watch_timeout_is_explicitly_overridable() -> None:
    assert console.options(["release"]).timeout == 86400
    assert console.options(["release", "--timeout", "90"]).timeout == 90
    assert console.options(["watch"]).timeout == 900


def test_terminal_restores_descriptors_on_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess
    import sys

    from forge_core.terminal import dashboard

    monkeypatch.delenv("FORGE_TERMINAL_OWNER", raising=False)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(os, "get_terminal_size", lambda *_: os.terminal_size((110, 28)))
    before = [os.fstat(fd).st_ino for fd in (1, 2)]
    with pytest.raises(KeyboardInterrupt), dashboard("Interrupt"):
        subprocess.run(
            [sys.executable, "-c", "import os; os.write(1,b'out'); os.write(2,b'err')"],
            check=True,
        )
        raise KeyboardInterrupt
    assert [os.fstat(fd).st_ino for fd in (1, 2)] == before
    assert next(tmp_path.glob("forge-*.log")).read_bytes() == b"outerr"
    assert "FORGE_TERMINAL_OWNER" not in os.environ


def test_cleanup_excludes_tagged_and_container_references() -> None:
    import subprocess

    script = (Path(__file__).parents[1] / "infrastructure/vps_maintenance.sh").read_text()
    policy = script[script.index("candidates() {") : script.index('echo "Unreferenced')]
    fake = """
podman_as_service() {
    case "$1" in
        images) printf '%064d\\n' 1 2 3 ;;
        image) if [[ ${!#} == *1 ]]; then echo 1; else echo 0; fi ;;
        ps) if [[ ${!#} == *2 ]]; then echo container; fi ;;
        *) return 2 ;;
    esac
}
candidates
"""
    assert subprocess.check_output(["bash", "-ec", policy + fake], text=True) == f"{3:064d}\n"


def test_dashboard_interrupt_during_start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Stop partially initialized Rich output and restore both descriptor identities."""
    from forge_core.terminal import dashboard

    monkeypatch.delenv("FORGE_TERMINAL_OWNER", raising=False)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    live = Mock()
    live.start.side_effect = KeyboardInterrupt
    monkeypatch.setattr("forge_core.terminal.Live", Mock(return_value=live))
    before = [(os.fstat(fd).st_ino, os.get_inheritable(fd)) for fd in (1, 2)]
    with pytest.raises(KeyboardInterrupt), dashboard("Provision"):
        pytest.fail("Interrupted start entered the session")
    live.stop.assert_called_once_with()
    assert before == [(os.fstat(fd).st_ino, os.get_inheritable(fd)) for fd in (1, 2)]
    assert "FORGE_TERMINAL_OWNER" not in os.environ


def test_dashboard_nested_owner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from forge_core.live_report import LiveReport
    from forge_core.terminal import dashboard

    monkeypatch.delenv("FORGE_TERMINAL_OWNER", raising=False)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    factory = Mock()
    monkeypatch.setattr("forge_core.terminal.Live", factory)
    with dashboard("Qualification") as parent:
        with dashboard("Child") as nested:
            assert nested is parent
            assert LiveReport(provisioning=True).live is None
        factory.return_value.stop.assert_not_called()
    factory.assert_called_once()
    factory.return_value.stop.assert_called_once_with()


def test_terminal_consumes_structured_progress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from forge_core.live_report import LiveReport
    from forge_core.terminal import dashboard

    monkeypatch.delenv("FORGE_TERMINAL_OWNER", raising=False)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(
        os,
        "get_terminal_size",
        lambda *_: os.terminal_size((100, 40)),
    )

    factory = Mock()
    monkeypatch.setattr("forge_core.terminal.Live", factory)
    observed = []

    def render(report: LiveReport) -> str:
        observed.append(report)
        return "dashboard"

    monkeypatch.setattr(LiveReport, "dashboard", render)

    with dashboard("Quality"):
        os.write(1, b'FORGE_PLAN ["pytest"]\n')
        os.write(1, b'FORGE_STAGE ["pytest","RUN",0]\n')
        os.write(1, b'\x1eFORGE_TEST [5,10,0,"test_example"]\n')
        os.write(1, b'Forge live {"tree_cpu_percent":75}\n')

        frame = factory.call_args.kwargs["get_renderable"]
        frame()

        report = observed[-1]
        assert report.planned_names == {"pytest"}
        assert report.events[0].outcome == "RUN"
        assert report.pytest_reported == 5
        assert report.pytest_percent == 50
        assert report.performance_latest["tree_cpu_percent"] == 75

        frame()
        assert len(report.events) == 1

        os.write(1, b'FORGE_STAGE ["pytest","PASS",2]\n')
        frame()
        assert report.events[0].outcome == "PASS"


def test_terminal_progress_forwarding_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from forge_core.live_report import LiveReport, terminal_stream

    monkeypatch.setenv("FORGE_TERMINAL_OWNER", "123")
    monkeypatch.delenv("FORGE_STAGE_STREAM", raising=False)
    monkeypatch.delenv("FORGE_DEBUG_PROGRESS", raising=False)

    record = b'\x1eFORGE_TEST [2, 4, 0, "test_a"]\n'

    ordinary = LiveReport(plain=True)
    assert ordinary.plain_output(record) == b""
    assert ordinary.pytest_percent == 50

    token = terminal_stream.set(True)
    try:
        attached = LiveReport(plain=True)
        passive = LiveReport(plain=True, passive=True)
    finally:
        terminal_stream.reset(token)

    assert attached.plain_output(record[:8]) == b""
    assert attached.plain_output(record[8:]) == record
    assert attached.pytest_percent == 50

    assert passive.plain_output(record) == b""
    assert not LiveReport(plain=True).forward_progress


def test_terminal_rejects_oversized_record_fragments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from forge_core.live_report import LiveReport
    from forge_core.terminal import dashboard

    monkeypatch.delenv("FORGE_TERMINAL_OWNER", raising=False)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(
        os,
        "get_terminal_size",
        lambda *_: os.terminal_size((100, 40)),
    )

    factory = Mock()
    monkeypatch.setattr("forge_core.terminal.Live", factory)
    observed: list[LiveReport] = []

    def render(report: LiveReport) -> str:
        observed.append(report)
        return "dashboard"

    monkeypatch.setattr(LiveReport, "dashboard", render)

    with dashboard("Quality"):
        os.write(1, b"x" * 65536)
        os.write(1, b'FORGE_STAGE ["injected","PASS",0]\n')
        os.write(1, b'FORGE_PLAN ["pytest"]\n')
        os.write(1, b'FORGE_STAGE ["pytest","RUN",0]\n')

        frame = factory.call_args.kwargs["get_renderable"]

        for _ in range(4):
            frame()

        report = observed[-1]
        assert report.planned_names == {"pytest"}
        assert not any(event.name == "injected" for event in report.events)
        assert any(event.name == "pytest" and event.outcome == "RUN" for event in report.events)
