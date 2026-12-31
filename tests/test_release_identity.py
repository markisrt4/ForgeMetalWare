"""Cross-adapter release identity and observation authentication."""

from contextlib import closing
from pathlib import Path

import pytest

from forge_release.evidence import database, latest, record
from forge_release.workflow_identity import require_run


@pytest.mark.parametrize("field", ["id", "event", "head_sha", "path", "head_repository"])
def test_mismatched_dispatch(field: str) -> None:
    row = {
        "id": 1,
        "event": "workflow_dispatch",
        "path": ".github/workflows/check.yml",
        "head_sha": "a" * 40,
        "head_branch": "main",
        "repository": {"id": 3},
        "head_repository": {"id": 3},
    }
    row[field] = True if field == "id" else "other"
    with pytest.raises(ValueError):
        require_run(row, 1, "check.yml", "main", repository_id=3, revision="a" * 40)


def test_authenticated_receipt_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    scope = "example/product@1.0.0"
    record("product-approval", scope, {"request": "old"})
    record("product-approval", scope, {"request": "new"})
    assert latest("product-approval", scope)["request"] == "new"
    with closing(database()) as db, db:
        db.execute("DELETE FROM observations WHERE rowid=(SELECT max(rowid) FROM observations)")
    with pytest.raises(ValueError, match="authentication"):
        latest("product-approval", scope)


@pytest.mark.parametrize("names", [("publish", "certify"), ("install",), ("rollout",)])
def test_certification_evidence(names: tuple[str, ...]) -> None:
    from unittest.mock import Mock

    from forge_release.certification_service import reconcile_certification

    provider = Mock()
    run = {"id": 45, "status": "completed", "conclusion": "success", "run_attempt": 1}
    jobs = [
        {"run_id": 45, "name": name, "status": "completed", "conclusion": "success"}
        for name in names
    ]
    verify = Mock()
    for invalid in (jobs[:-1], jobs + jobs, [*jobs[:-1], dict(jobs[-1], run_id=46)]):
        provider.jobs.return_value = invalid
        result = reconcile_certification(provider, 45, names, lambda: run, verify)
        assert result["state"] == "failed"
    verify.assert_not_called()
    provider.jobs.return_value = jobs
    observe = Mock(side_effect=[run, dict(run, run_attempt=2)])
    with pytest.raises(ValueError, match="changed"):
        reconcile_certification(provider, 45, names, observe, verify)
    verify.assert_called_once()
    provider.dispatch.assert_not_called()
