"""Read-only release readiness checks before expensive qualification."""

from forge_core.ecosystem import Record
from forge_release.provider import GitHub, request


def preflight(
    provider: GitHub, policy: Record, branch: str, revision: str
) -> Record:
    """Reject stale sources and non-fast-forward targets without mutating refs."""
    rules = policy.get("policy", {})
    target = rules.get("branch")
    if policy.get("distribution") != provider.repository or not target:
        raise ValueError("Release requires a matching distribution and target policy")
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
        "repository": provider.repository,
        "source": branch,
        "revision": revision,
        "target": target,
        "target_revision": previous,
        "ahead": comparison.get("ahead_by"),
    }
