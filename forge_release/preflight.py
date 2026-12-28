"""Read-only release readiness checks before expensive qualification."""

from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.discovery import ReleaseContext, resolve
from forge_release.provider import GitHub, request


def preflight(
    provider: GitHub,
    policy: Record,
    branch: str,
    revision: str,
    *,
    context: ReleaseContext | None = None,
) -> Record:
    """Reject stale sources and non-fast-forward targets without mutating refs."""
    context = context or resolve(Path.cwd(), expected=provider.repository)
    context.require_match(provider.repository, branch, revision, policy)
    context.verify_files(Path.cwd())
    target = context.contract["target"]
    identity = provider.identity()
    if not identity.get("permissions", {}).get("push"):
        raise ValueError("Release requires repository push permission")
    if not branch or not revision or provider.revision(branch) != revision:
        raise ValueError("Source branch is missing or has moved")
    previous = provider.revision(target)
    comparison = request(f"{provider.base}/compare/{previous}...{revision}")
    if comparison.get("status") not in {"ahead", "identical"}:
        raise ValueError(
            f"Cannot fast-forward {target}: "
            f"{comparison.get('behind_by', '?')} target-only commits; "
            "reconcile the source branch before qualification"
        )
    return {
        "state": "verified",
        **context.binding(previous),
        "ahead": comparison.get("ahead_by"),
    }
