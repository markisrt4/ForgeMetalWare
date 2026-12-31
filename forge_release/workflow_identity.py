"""Shared dispatch identity checks, independent of operation-specific retry policy."""

from forge_core.ecosystem import Record
from forge_release.artifact_metadata import positive
from forge_release.provider import Provider


def require_run(
    row: Record,
    number: int,
    workflow: str,
    branch: str,
    *,
    repository: str | None = None,
    repository_id: int | None = None,
    owner_id: int | None = None,
    revision: str | None = None,
    title: str | None = None,
    workflow_id: int | None = None,
    attempt: int | None = None,
) -> None:
    """Check both repositories and every supplied field before accepting a receipt."""
    if not repository and repository_id is None:
        raise ValueError("Missing workflow tenant")
    expected = {
        "id": positive(number),
        "event": "workflow_dispatch",
        "path": ".github/workflows/" + workflow,
        "head_branch": branch,
        "head_sha": revision,
        "display_title": title,
        "workflow_id": workflow_id,
        "run_attempt": attempt,
    }
    for field, value in expected.items():
        if value is None:
            continue
        actual = row.get(field)
        if type(actual) is not type(value) or actual != value:
            raise ValueError(
                f"Publication run identity mismatch: {field}: "
                f"expected {value!r}, observed {actual!r}"
            )
    for key in ("repository", "head_repository"):
        repo = row.get(key)
        if (
            not isinstance(repo, dict)
            or (repository is not None and repo.get("full_name") != repository)
            or (repository_id is not None and positive(repo.get("id")) != positive(repository_id))
            or (owner_id is not None and positive(repo["owner"]["id"]) != positive(owner_id))
        ):
            raise ValueError(f"Publication run tenant mismatch: {key}")


def verify_run(
    plan: Record, row: Record, number: int, correlation: str, role: str = "publication"
) -> None:
    """Independent workflows require first attempt, approved definition ID and exact title."""
    workflow = plan[role]["workflow"]
    require_run(
        row,
        number,
        workflow,
        plan["target"],
        repository=plan["repository"],
        repository_id=positive(plan["repository_id"]),
        owner_id=positive(plan["owner_id"]),
        revision=plan["revision"],
        workflow_id=positive(plan["workflows"][workflow]["id"]),
        attempt=1,
        title=f"Forge {role} / {correlation}",
    )


def correlated_runs(provider: Provider, plan: Record, role: str, token: str) -> list[int]:
    """Return every exact match so reconciliation can distinguish conflicts."""
    matches = []
    for row in candidate_runs(provider, plan, role):
        if row.get("display_title") == f"Forge {role} / {token}":
            verify_run(plan, row, positive(row["id"]), token, role)
            matches.append(row["id"])
    return matches


def recovery_runs(
    provider: Provider, branch: str, revision: str, workflow: str
) -> list[Record]:
    """Never infer a unique recovery match from the provider's capped recent page."""
    rows = provider.runs(branch, revision, workflow)
    if len(rows) >= 20:
        raise ValueError("Candidate workflow history may be truncated")
    return rows


def candidate_runs(provider: Provider, plan: Record, role: str) -> list[Record]:
    """Find product dispatches within the exact candidate scope."""
    rows = recovery_runs(provider, plan["target"], plan["revision"], plan[role]["workflow"])
    return [row for row in rows if row["event"] == "workflow_dispatch"]
