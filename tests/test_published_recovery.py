"""Forge-platform v0.4.0 recovery with no authority to repeat a workflow."""

from unittest.mock import Mock

import pytest

from forge_release import published_recovery as recovery
from forge_release.product_certification import resume_product


@pytest.mark.parametrize(
    "scenario",
    ["interrupted", "missing", "ambiguous", "drift", "pretag", "moved", "digest", "actor"],
)
def test_platform_040(monkeypatch: pytest.MonkeyPatch, scenario: str) -> None:
    repo = "markisrt4/forge-platform"
    sha = "25627fcbb2b77de5ecd8026b4b6e580027db7133"
    context = Mock(repository=repo, revision=sha, version="0.4.0")
    plan = dict(
        repository=repo,
        revision=sha,
        version="0.4.0",
        tag="v0.4.0",
        target="main",
        publication={"workflow": "publish-release.yml"},
        certification={"workflow": "certify-release.yml", "job": "certify"},
    )
    context.describe.return_value = plan
    host = Mock(repository=repo)
    tenant = dict(full_name=repo, owner={"id": 1}, id=2, default_branch="main")
    host.identity.return_value = tenant
    host.branch_revision.return_value = sha
    host.releases.return_value = [{"tag_name": "v0.4.0", "published_at": "2026-01-01"}]
    publish, certify = 52899047331, 52899449009
    publication = "6e2fd19a-506f-4b3c-9b3c-c41b2d92e508"
    certification = "9023af27-631b-435b-b2b2-d3e3eee3bae6"
    rows = {}
    workflows = {}
    for role, number, token in [
        ("publication", publish, publication),
        ("certification", certify, certification),
    ]:
        name = plan[role]["workflow"]
        workflows[name] = dict(id=number, correlated=True, requirements={})
        rows[number] = dict(
            id=number,
            repository=tenant,
            head_repository=tenant,
            workflow_id=number,
            event="workflow_dispatch",
            path=".github/workflows/" + name,
            run_attempt=1,
            actor={"login": "markisrt4"},
            head_sha=sha,
            head_branch="main",
            display_title=f"Forge {role} / {token}",
            status="completed",
            conclusion="success",
            created_at="2026-01-02",
            updated_at="2026-01-01",
        )
    host.run.side_effect = rows.__getitem__
    host.runs.side_effect = lambda branch, revision, name: (
        [rows[workflows[name]["id"]]] * (2 if scenario == "ambiguous" else 1)
    )
    host.jobs.return_value = [
        dict(name="certify", run_id=certify, status="completed", conclusion="success")
    ]
    assets = dict(release_id=504891724, assets=[{"id": "sdk"}], provenance={"sha256": "a" * 64})
    evidence = dict(
        plan=dict(plan, workflows=workflows, repository_id=2, owner_id=1),
        request=certification,
        run_id=None,
        binding=dict(
            publication_run=publish,
            publication_request=publication,
            provenance_sha256="a" * 64,
            release_id=504891724,
            assets=assets["assets"],
        ),
    )
    monkeypatch.setattr("forge_release.product_certification.latest", Mock(return_value={}))
    monkeypatch.setattr(recovery, "latest", Mock(return_value={}))
    monkeypatch.setattr(recovery, "workflow_plan", Mock(return_value=workflows))
    monkeypatch.setattr(recovery, "verify_assets", Mock(return_value=assets))
    monkeypatch.setattr(
        recovery, "history", Mock(return_value={} if scenario == "missing" else evidence)
    )
    if scenario == "drift":
        rows[certify]["head_sha"] = "d" * 40
    if scenario == "moved":
        host.branch_revision.side_effect = [sha, "a" * 40]
    if scenario == "digest":
        evidence["binding"]["provenance_sha256"] = "0" * 64
    if scenario == "actor":
        rows[certify]["actor"] = {"login": "other"}
    if scenario == "pretag":
        from forge_release.orchestrate import unclaimed_publication

        rows[publish].update(status="in_progress", conclusion=None)
        pending = unclaimed_publication(host, evidence["plan"], True)
        assert pending["run_id"] == publish and pending["state"] == "pending"
        host.dispatch.assert_not_called()
        return
    args = Mock(action="release")
    if scenario in ("ambiguous", "drift", "moved", "digest", "actor"):
        with pytest.raises(ValueError):
            resume_product(host, args, context)
    else:
        result = resume_product(host, args, context)
        assert result["state"] == ("pending" if scenario == "missing" else "verified")
        assert result["read_only"] and result["certification_run"] == certify
        assert result["run_id"] == publish
    host.dispatch.assert_not_called()
    host.guarded_ref.assert_not_called()
