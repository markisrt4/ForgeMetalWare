"""Exercise release certification without remote actions."""

import io
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from development import release_certification as certification

OWNER = "example-org"
CENTRAL = f"{OWNER}/forge-ci"
SHA = "a" * 40
REQUEST = f"release-123-example-{SHA}"
TITLE = f"Forge CI / example / main / {SHA} / {REQUEST}"
CONTEXT = certification.Certification(OWNER, CENTRAL, "maintainer", "former", "123")


def run(run_id: int, status: str = "completed", conclusion: str = "success") -> dict[str, Any]:
    """Build a correlated run response as returned by the GitHub API."""
    return {
        "id": run_id,
        "status": status,
        "conclusion": conclusion,
        "display_title": TITLE,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "actor": {"login": "maintainer"},
        "run_attempt": 1,
    }


@pytest.mark.parametrize(
    ("scenario", "should_dispatch", "passed", "expected"),
    [
        ("success", False, True, "reused"),
        ("active", False, True, "reused"),
        ("failed", True, True, "dispatched"),
        ("immediate_failure", True, False, "validation outcome failure"),
        ("new", True, True, "dispatched"),
        ("changed", True, True, "dispatched"),
        ("wrong_actor", True, True, "dispatched"),
        ("ambiguous", True, True, "dispatched"),
        ("delayed", True, True, "dispatched"),
        ("transient", True, True, "dispatched"),
        ("monitoring_unavailable", False, False, "monitoring unavailable"),
        ("missing_gate", False, False, "lacks read-only full-gate evidence"),
    ],
)
def test_release_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    should_dispatch: bool,
    passed: bool,
    expected: str,
) -> None:
    """Reuse eligible runs and reconcile ambiguous dispatch responses."""
    history: list[dict[str, Any]] = []
    if scenario in {"failed", "ambiguous", "immediate_failure"}:
        history.append(run(10, conclusion="failure"))
    if scenario in {"success", "missing_gate", "monitoring_unavailable"}:
        history.append(run(10))
    if scenario == "changed":
        history.append(run(10) | {"display_title": TITLE.replace(SHA, "b" * 40)})
    if scenario == "wrong_actor":
        history.append(run(10) | {"actor": {"login": "other"}})
    if scenario == "active":
        history.append(run(10, status="queued", conclusion=""))
    clock = 0.0
    dispatches = searches = reads = 0

    def sleep(seconds: float) -> None:
        nonlocal clock
        clock += seconds

    def github(
        path: str, *, deadline: float, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        nonlocal dispatches, searches, reads
        if path.endswith("/commits/main"):
            return {"sha": SHA}
        if path.endswith("/dispatches"):
            assert payload is not None
            assert payload["return_run_details"] is True
            assert payload["inputs"] == {
                "repository": "example",
                "branch": "main",
                "expected_sha": SHA,
                "request_id": REQUEST,
                "apply": "false",
                "full_gate": "true",
                "report_status": "true",
            }
            dispatches += 1
            if scenario == "ambiguous":
                raise certification.MonitoringError("connection dropped after submit")
            if scenario == "delayed":
                return {}
            return {"workflow_run_id": 11}
        if "/runs?" in path:
            searches += 1
            if scenario == "delayed" and searches == 1:
                return {"total_count": 0, "workflow_runs": []}
            return {"total_count": 2, "workflow_runs": [run(10), run(11)]}
        if path.endswith("/jobs?per_page=100"):
            jobs = [
                {"name": "gate", "conclusion": "success"},
                {"name": "report", "conclusion": "success"},
                {"name": "publish", "conclusion": "skipped"},
            ]
            return {"jobs": jobs[1:] if scenario == "missing_gate" else jobs}
        assert path.endswith(f"/runs/{11 if should_dispatch else 10}")
        reads += 1
        if scenario == "monitoring_unavailable":
            return run(10, status="in_progress", conclusion="")
        if scenario == "transient" and reads == 1:
            raise certification.MonitoringError("temporarily unavailable")
        conclusion = "failure" if scenario == "immediate_failure" else "success"
        return run(11 if should_dispatch else 10, conclusion=conclusion)

    monkeypatch.setattr(certification, "github", github)
    monkeypatch.setattr(certification.time, "monotonic", lambda: clock)
    monkeypatch.setattr(certification.time, "sleep", sleep)
    success, message = certification.certify(CONTEXT, "example", "main", history)
    assert success is passed
    assert dispatches == int(should_dispatch)
    assert expected in message


def test_history_paginates_past_recent_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep eligible older successes available beyond the first page."""

    def github(path: str, *, deadline: float) -> dict[str, Any]:
        page = int(parse_qs(urlparse(path).query)["page"][0])
        recent = [run(number, conclusion="failure") for number in range(100)]
        runs = recent if page == 1 else [run(100)]
        return {"total_count": 101, "workflow_runs": runs}

    monkeypatch.setattr(certification, "github", github)
    first = datetime(2026, 1, 1, tzinfo=UTC)
    last = datetime(2026, 12, 1, tzinfo=UTC)
    endpoint = f"{CONTEXT.workflow}/runs"
    history = certification.workflow_history(endpoint, first, last, 60)
    assert certification.select_run(history) == run(100)


def test_consumer_api_failure_is_isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Write results for every consumer when one branch lookup fails."""

    def github(path: str, *, deadline: float) -> dict[str, Any]:
        if path.endswith("/actions/runs/123"):
            return {
                "head_branch": "main",
                "event": "workflow_dispatch",
                "path": ".github/workflows/package-release.yml",
                "actor": {"login": "maintainer"},
                "created_at": "2020-01-01T00:00:00Z",
            }
        if "/runs?" in path:
            return {"total_count": 1, "workflow_runs": [run(10)]}
        if "/unavailable/commits/" in path:
            raise certification.MonitoringError("rate limited")
        if path.endswith("/commits/main"):
            return {"sha": SHA}
        if path.endswith("/runs/10"):
            return run(10)
        assert path.endswith("/jobs?per_page=100")
        return {
            "jobs": [
                {"name": "gate", "conclusion": "success"},
                {"name": "report", "conclusion": "success"},
                {"name": "publish", "conclusion": "skipped"},
            ]
        }

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.delenv("FORGE_CI_CERTIFICATION_RUN_ID", raising=False)
    monkeypatch.setenv("FORGE_CI_ACTOR", "maintainer")
    monkeypatch.setenv("GH_REPO", CENTRAL)
    monkeypatch.setattr(sys, "argv", ["release_certification.py", OWNER])
    registry = io.StringIO("unavailable\tmain\tinstaller\nexample\tmain\tinstaller\n")
    monkeypatch.setattr(sys, "stdin", registry)
    monkeypatch.setattr(certification, "github", github)
    assert certification.main() == 1
    assert "unavailable@unknown: monitoring unavailable" in summary.read_text()
    assert f"example@{SHA}: validation passed" in summary.read_text()


def test_ambiguous_dispatch_is_not_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report an unresolved attempt when GitHub never exposes a dispatch receipt."""
    clock = 0.0
    submitted = 0

    def sleep(seconds: float) -> None:
        nonlocal clock
        clock += seconds

    def github(
        path: str, *, deadline: float, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        nonlocal submitted
        if payload is not None:
            submitted += 1
            raise certification.MonitoringError("no response")
        return {"total_count": 0, "workflow_runs": []}

    monkeypatch.setattr(certification, "github", github)
    monkeypatch.setattr(certification.time, "monotonic", lambda: clock)
    monkeypatch.setattr(certification.time, "sleep", sleep)
    expected = "reconcile .* before retrying"
    with pytest.raises(certification.MonitoringError, match=expected):
        certification.dispatch(CONTEXT, "example", "main", SHA, REQUEST, TITLE, set())
    assert submitted == 1
    assert clock == certification.DISCOVERY_TIMEOUT


def test_github_read_retries_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry transient reads while never retrying a dispatch request."""
    clock = 0.0
    calls = 0

    def sleep(seconds: float) -> None:
        nonlocal clock
        clock += seconds

    def fail(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        raise OSError("temporarily unavailable")

    monkeypatch.setattr(certification.subprocess, "run", fail)
    monkeypatch.setattr(certification.time, "monotonic", lambda: clock)
    monkeypatch.setattr(certification.time, "sleep", sleep)
    with pytest.raises(certification.MonitoringError, match="unavailable"):
        certification.github("repos/example", deadline=60)
    assert calls == certification.READ_ATTEMPTS
    with pytest.raises(certification.MonitoringError, match="unavailable"):
        certification.github("repos/example", deadline=60, payload={"ref": "main"})
    assert calls == certification.READ_ATTEMPTS + 1
