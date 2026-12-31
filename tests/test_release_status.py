"""Exercise hosted progress, failure diagnostics and unchanged read-only JSON behavior."""

from contextlib import nullcontext
from io import StringIO
from unittest.mock import Mock

import pytest
from rich.console import Console

from forge_core.ecosystem import Record
from forge_release.operations import monitor
from forge_release.release_status import ReleaseStatus

REPO = "example/platform"
SHA = "a" * 40


def run(status: str = "in_progress", conclusion: str | None = None) -> Record:
    return {
        "id": 42,
        "repository": {"full_name": REPO},
        "head_sha": SHA,
        "status": status,
        "conclusion": conclusion,
        "path": ".github/workflows/native-certification.yml",
        "html_url": "https://github.com/example/platform/actions/runs/42",
        "run_attempt": 1,
    }


def job(runtime: str, status: str, conclusion: str | None) -> Record:
    return {
        "name": f"certify ({runtime})",
        "status": status,
        "conclusion": conclusion,
        "steps": [
            {"name": "Setup", "status": "completed", "conclusion": "success"},
            {"name": "Build and certify native image", "status": status, "conclusion": conclusion},
        ],
    }


def rendered(display: ReleaseStatus, stream: StringIO) -> str:
    stream.seek(0)
    stream.truncate()
    display.console.print(display.render())
    return stream.getvalue()


@pytest.mark.parametrize("width", [48, 100])
def test_progress_and_failure(width: int) -> None:
    """Display real active/failed steps and distinguish pending release phases."""
    stream = StringIO()
    display = ReleaseStatus(
        Console(file=stream, width=width, color_system=None), REPO, SHA, "0.12.3"
    )
    display.mark("Local qualification", "PASS")
    display.mark("native-certification.yml", "RUN")
    display.mark("main integration", "WAIT")
    provider = Mock()
    provider.jobs.return_value = [
        job("docker", "in_progress", None),
        job("podman", "completed", "success"),
    ]
    display.observe(provider, [run()])
    text = rendered(display, stream)
    assert "1/2 jobs" in text and "1/2 steps" in text
    assert "certify (docker)" in text and "certify (podman)" in text
    assert "Build and certify native image" in text
    assert "Native certification" in text and "main integration" in text
    assert "Updated" in text

    provider.jobs.return_value = [job("docker", "completed", "failure")]
    provider.logs.return_value = (
        "ModuleNotFoundError: No module named 'packaging'\n"
        "RuntimeError: Native validation failed token=private-token"
    )
    display.observe(provider, [run("completed", "failure")])
    display.mark("native-certification.yml", "FAIL")
    text = rendered(display, stream)
    assert "FAIL" in text and "ModuleNotFoundError" in text and "packaging" in text
    assert "private-token" not in text and "github.com/example" in text
    display.observe(provider, [run("completed", "failure")])
    provider.logs.assert_called_once_with(42, diagnostic=True)


def test_job_details_failure_is_not_a_gate_failure() -> None:
    """A supplemental read error keeps known job details and shows a warning."""
    stream = StringIO()
    display = ReleaseStatus(Console(file=stream, width=100), REPO, SHA)
    provider = Mock()
    provider.jobs.side_effect = [[job("docker", "in_progress", None)], OSError("unavailable")]
    display.observe(provider, [run()])
    display.observe(provider, [run()])
    text = rendered(display, stream)
    assert "Job details unavailable" in text and "certify (docker)" in text


def test_monitor_plain_keeps_existing_report(monkeypatch: pytest.MonkeyPatch) -> None:
    """Headless and JSON consumers do not request extra jobs or logs."""
    monkeypatch.setattr("forge_release.operations.record", Mock())
    provider = Mock()
    provider.run.return_value = run("completed", "failure")
    report = monitor(provider, REPO, [42], SHA, 1, True)
    assert set(report) == {"state", "elapsed", "runs"}
    assert report["state"] == "failed"
    provider.jobs.assert_not_called()
    provider.logs.assert_not_called()


@pytest.mark.parametrize("include_recovery", [False, True])
def test_plain_recovery_contract(monkeypatch: pytest.MonkeyPatch, include_recovery: bool) -> None:
    """Persist the original run even when returning only legacy JSON fields."""
    record = Mock()
    monkeypatch.setattr("forge_release.operations.record", record)
    provider = Mock()
    provider.run.return_value = run("completed", "failure")
    report = monitor(
        provider,
        REPO,
        [42],
        SHA,
        1,
        True,
        original_run=17,
        include_recovery=include_recovery,
    )
    watch, observation = record.call_args_list
    assert watch.args[2]["original_run"] == 17
    assert observation.args[2]["recovery"]
    if include_recovery:
        assert report["recovery"] == observation.args[2]["recovery"]
        assert report["original_run"] == 17
    else:
        assert set(report) == {"state", "elapsed", "runs"}
    provider.jobs.assert_not_called()
    provider.logs.assert_not_called()
    provider.history.assert_not_called()


def test_monitor_checks_identity_before_details(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never look at supplemental diagnostics for a different revision."""
    monkeypatch.setattr("forge_release.operations.record", Mock())
    provider = Mock()
    provider.run.return_value = dict(run("completed", "success"), head_sha="b" * 40)
    display = Mock()
    display.watching.return_value = nullcontext()
    with pytest.raises(ValueError, match="Run identity mismatch"):
        monitor(provider, REPO, [42], SHA, 1, False, display=display)
    display.observe.assert_not_called()


def test_interactive_monitor_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Render final failed workflow details while preserving the original report."""
    monkeypatch.setattr("forge_release.operations.record", Mock())
    stream = StringIO()
    display = ReleaseStatus(Console(file=stream, width=64, color_system=None), REPO, SHA)
    display.mark("native-certification.yml", "RUN")
    provider = Mock()
    provider.run.return_value = run("completed", "failure")
    provider.jobs.return_value = [job("podman", "completed", "failure")]
    provider.logs.return_value = "ModuleNotFoundError: No module named 'packaging'"
    report = monitor(provider, REPO, [42], SHA, 1, False, display=display)
    assert report["state"] == "failed"
    assert display.phases["native-certification.yml"] == "FAIL"
    assert "packaging" in stream.getvalue()
    provider.control.assert_not_called()
    provider.dispatch.assert_not_called()


def test_orchestration_does_not_integrate_failed_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A richer display never converts failed certification into a release approval."""
    from argparse import Namespace

    from forge_release.discovery import BUILTIN
    from forge_release.orchestrate import qualify_and_integrate

    monkeypatch.setattr("forge_release.orchestrate.checkout", Mock(return_value=SHA))
    monkeypatch.setattr(
        "forge_release.orchestrate.preflight",
        Mock(return_value={"target": "main", "target_revision": "b" * 40}),
    )
    monkeypatch.setattr("forge_release.orchestrate.approval", Mock())
    monkeypatch.setattr("forge_release.orchestrate.require_local", Mock())
    monkeypatch.setattr(
        "forge_release.orchestrate.qualification_plan",
        Mock(
            return_value={
                "local": "verified",
                "hosted": [
                    {"workflow": "self-quality.yml", "state": "verified", "run_id": 41},
                    {"workflow": "native-certification.yml", "state": "running", "run_id": 42},
                ],
            }
        ),
    )
    verify = Mock()
    monkeypatch.setattr("forge_release.orchestrate.gate", verify)
    monkeypatch.setattr("forge_release.orchestrate.monitor", Mock(return_value={"state": "failed"}))
    provider = Mock()
    args = Namespace(
        repository=REPO,
        branch="candidate",
        revision=SHA,
        action="prepare-release",
        json=True,
        timeout=5,
    )
    context = Mock(
        contract_source=BUILTIN,
        contract={"qualification": ["self-quality.yml", "native-certification.yml"]},
        version="0.12.9",
    )
    result = qualify_and_integrate(provider, args, {}, context=context)
    context.recheck.assert_called_once()
    assert result == {"state": "failed", "stage": "native-certification.yml"}
    verify.assert_called_once()
    provider.integrate.assert_not_called()
    provider.dispatch.assert_not_called()


def test_native_skip_diagnostic_not_displaced_by_build_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Search complete logs before truncation, including guard messages with no exception."""
    import subprocess

    from forge_release.provider import GitHub

    log = (
        b"tests/test_native_docs.py::test_real_doxygen[True] SKIPPED (Doxygen unavailable)\n"
        b"Native integration tests skipped\n" + b"building package\n" * 10000
    )
    monkeypatch.setattr(
        "forge_release.provider.subprocess.run",
        Mock(return_value=subprocess.CompletedProcess([], 0, log, b"")),
    )
    provider = GitHub(REPO)
    assert "Native integration tests skipped" not in provider.logs(42)
    diagnostic = provider.logs(42, diagnostic=True)
    assert "Native integration tests skipped" in diagnostic
    assert "Doxygen unavailable" in diagnostic
    assert len(diagnostic) < 1000


def test_release_worker_options() -> None:
    from forge_release.console import options

    assert options(["validate", "--workers", "8"]).workers == "8"
    assert options(["prepare-release", "--serial"]).workers == "1"


@pytest.mark.parametrize("workers", ["8", "1", None])
def test_release_qualification_worker_forwarding(
    monkeypatch: pytest.MonkeyPatch, workers: str | None
) -> None:
    """Forward worker selection to the actual child command and preserve failure status."""
    from pathlib import Path

    from forge_release.evidence import validate

    root = Path.cwd()
    monkeypatch.setattr("forge_release.evidence.interpreter", Mock(return_value=Path("/python")))
    monkeypatch.setattr("forge_release.evidence.checkout", Mock(return_value="a" * 40))
    child = Mock(return_value=7)
    monkeypatch.setattr("forge_release.evidence.subprocess.call", child)
    receipt = Mock()
    monkeypatch.setattr("forge_release.evidence.require_local", receipt)
    assert validate(root, REPO, force=True, workers=workers) == 7
    command = child.call_args.args[0]
    assert command[:5] == ["/python", "-I", "-m", "forge_ci", "validate"]
    assert "--force" in command and "--no-cache-results" in command
    if workers is None:
        assert "--workers" not in command
    else:
        assert command[-2:] == ["--workers", workers]
    receipt.assert_not_called()


def test_nested_watching_reuses_release_lifecycle() -> None:
    """Hosted polling must not start a second terminal display."""
    display = ReleaseStatus(Console(file=StringIO()), REPO, SHA)
    with display.lifecycle():
        live = display.live
        assert live is not None
        with display.watching():
            assert display.live is live
        assert display.live is live
    assert display.live is None


def test_consumer_history_observation() -> None:
    """Keep matching consumer observations through supplemental read failures."""
    stream = StringIO()
    display = ReleaseStatus(Console(file=stream, width=100), REPO, SHA)
    provider = Mock()
    provider.run.return_value = {"created_at": "2026-12-27T00:00:00Z"}
    row = {
        **run("completed", "success"),
        "head_repository": {"full_name": REPO},
        "head_branch": "main",
        "event": "workflow_dispatch",
        "display_title": f"Forge CI / library / main / {SHA} / release-42-library-{SHA}",
    }
    provider.history.return_value = [
        row,
        {
            **row,
            "id": 43,
            "display_title": row["display_title"].replace("release-42", "release-41"),
        },
    ]
    display.observe_consumers(provider, 42)
    assert set(display.consumers) == {"library"}
    assert "library" in rendered(display, stream)
    provider.history.side_effect = OSError("unavailable")
    display.observe_consumers(provider, 42)
    assert set(display.consumers) == {"library"}
    display.reset_observations()
    assert not display.consumers


def test_registry_coverage_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disabled correction policy does not remove a release target."""
    monkeypatch.setattr("forge_release.operations.record", Mock())
    provider = Mock()
    workflow = dict(
        run("completed", "success"),
        path=".github/workflows/package-release.yml",
        created_at="2026-01-01T00:00:00Z",
    )
    provider.run.return_value = workflow
    provider.registry_content.side_effect = [
        b"""schema_version = 1
[repositories.library]
enabled = false
release = {branch="main", pins="installer"}
[repositories.missing]
release = {branch="master", pins="application"}
[repositories.tools]
enabled = true
""",
        b"schema_version = 1\n[repositories.inventory]\n",
    ]
    consumer = {
        **workflow,
        "id": 101,
        "run_attempt": 2,
        "run_started_at": "2026-01-01T00:01:00Z",
        "updated_at": "2026-01-01T00:01:13Z",
        "head_repository": {"full_name": REPO},
        "head_branch": "main",
        "event": "workflow_dispatch",
        "display_title": f"Forge CI / library / main / {SHA} / release-42-library-{SHA}",
    }
    provider.history.return_value = [
        dict(consumer, id=100, run_attempt=1, conclusion="failure"),
        consumer,
        consumer,
        dict(
            consumer, id=102, display_title=consumer["display_title"].replace("library", "missing")
        ),
    ]
    report = monitor(provider, REPO, [42], SHA, 1, True)
    assert set(report) == {"state", "elapsed", "runs"}
    assert report["state"] == "verified"
    summary = report["runs"][0]["certification_progress"]
    assert (summary["completed"], summary["total"]) == (1, 2)
    rows = summary["repositories"]
    assert rows["library"]["state"] == "passed"
    assert rows["library"]["seconds"] == 13
    assert rows["library"]["retries"] == 2
    assert rows["missing"]["state"] == "unavailable"
    assert "no matching" in rows["missing"]["reason"]
    assert rows["tools"]["state"] == "excluded"
    assert "missing registry" in rows["inventory"]["reason"]
    provider.dispatch.assert_not_called()
    provider.jobs.assert_not_called()


def test_narrow_coverage_survives_unavailable_history() -> None:
    """Report all planned targets even if history cannot be read."""
    stream = StringIO()
    display = ReleaseStatus(Console(file=stream, width=38, color_system=None), REPO, SHA)
    provider = Mock()
    provider.run.return_value = dict(run(), created_at="2026-01-01T00:00:00Z")
    provider.registry_content.return_value = (
        b'schema_version=1\n[repositories.alpha]\nrelease={branch="main",pins="installer"}\n'
    )
    provider.history.return_value = []
    display.observe_consumers(provider, 42)
    assert "planned alpha" in rendered(display, stream)
    provider.history.side_effect = OSError("offline")
    display.observe_consumers(provider, 42)
    assert "unavailable alpha" in rendered(display, stream)
    assert display.coverage.coverage()["completed"] == 0


@pytest.mark.parametrize(
    ("status", "conclusion", "expected"),
    [
        ("queued", None, "queued"),
        ("in_progress", None, "running"),
        ("completed", "failure", "failed"),
        ("completed", "skipped", "skipped"),
        ("completed", None, "unavailable"),
    ],
)
def test_consumer_states(status: str, conclusion: str | None, expected: str) -> None:
    from forge_release.consumer_progress import ConsumerProgress

    scope = ConsumerProgress(REPO)
    scope.loaded = True
    scope.targets["client"] = "main"
    scope.attempts["client"] = {42: 1}
    scope.consumers["client"] = run(status, conclusion)
    summary = scope.coverage()
    assert summary["repositories"]["client"]["state"] == expected
    assert summary["completed"] == int(expected in {"failed", "skipped"})


def test_direct_recovery_watch_preserves_unresolved_inventory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A broken dependency graph cannot make registered consumers disappear."""
    monkeypatch.setattr("forge_release.operations.record", Mock())
    provider = Mock()
    recovery = dict(
        run("completed", "failure"),
        path=".github/workflows/resume-release.yml",
        display_title="Resume release / certification / 0.12.12 / 17 / initial / request",
    )
    provider.run.side_effect = [recovery, {"created_at": "2026-01-01T00:00:00Z"}]
    provider.registry_content.side_effect = [
        b"""schema_version = 1
[repositories.library]
release = {branch="main", pins="installer"}
[release_dependencies]
library = ["missing"]
""",
        b"schema_version=1\n[repositories.inventory]\n",
    ]
    provider.history.return_value = []
    report = monitor(provider, REPO, [42], SHA, 1, True)
    provider.run.assert_called_with(17)
    assert report["state"] == "failed"
    coverage = report["runs"][0]["certification_progress"]
    assert coverage["total"] is None
    assert set(coverage["repositories"]) == {"library", "inventory"}
    assert all(row["state"] == "unavailable" for row in coverage["repositories"].values())
    provider.dispatch.assert_not_called()


def test_retry_does_not_regress_to_stale_attempt() -> None:
    from forge_release.consumer_progress import ConsumerProgress

    provider = Mock()
    provider.run.return_value = {"created_at": "2026-01-01T00:00:00Z"}
    row = dict(
        run("in_progress"),
        head_repository={"full_name": REPO},
        head_branch="main",
        event="workflow_dispatch",
        display_title=f"Forge CI / library / main / {SHA} / release-17-library-{SHA}",
        run_attempt=2,
    )
    provider.history.side_effect = [
        [row],
        [dict(row, status="completed", conclusion="failure", run_attempt=1)],
    ]
    scope = ConsumerProgress(REPO)
    scope.observe_consumers(provider, 17)
    scope.observe_consumers(provider, 17)
    result = scope.coverage()["repositories"]["library"]
    assert result["state"] == "running"
    assert result["retries"] == 1


@pytest.mark.parametrize("forced", [True, False])
def test_qualification_arguments(forced: bool) -> None:
    """Release gates never recurse into evidence dispatch or select development caches."""
    from pathlib import Path

    from forge_ci.cli import qualification_argv

    command = qualification_argv(Path.cwd(), "2", True, force=forced)
    assert command[command.index("--profile") + 1] == "release"
    assert "--evidence-repository" not in command
    assert ("--force" in command) is forced
    assert ("--no-cache-results" in command) is forced
    assert command[-2:] == ["--workers", "2"]


def test_qualification_revision_drift(monkeypatch: pytest.MonkeyPatch) -> None:
    """A successful child cannot certify a concurrent replacement checkout."""
    from pathlib import Path

    from forge_release import evidence

    monkeypatch.setattr(evidence, "checkout", Mock(side_effect=["a" * 40, "b" * 40]))
    monkeypatch.setattr(evidence, "interpreter", Mock(return_value=Path("/python")))
    monkeypatch.setattr(evidence.subprocess, "call", Mock(return_value=0))
    with pytest.raises(ValueError, match="Checkout changed"):
        evidence.validate(Path.cwd(), REPO)


def test_local_evidence_detail() -> None:
    """Show the cache decision within the existing release display."""
    stream = StringIO()
    display = ReleaseStatus(Console(file=stream, width=100, color_system=None), REPO, SHA)
    display.mark("Local qualification", "RUN")
    display.qualification_detail = "Revalidating | Qualification severity changed"
    assert "Qualification severity changed" in rendered(display, stream)
    display.mark("Local qualification", "CACHED PASS")
    display.qualification_detail = "Reused equivalent tree from abcdef123456"
    assert "Reused equivalent tree" in rendered(display, stream)
