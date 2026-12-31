"""Reconcile release history and current checkout state for both dashboard views."""

import subprocess

from forge_core.ecosystem import Record
from forge_core.redaction import sanitize
from forge_release.discovery import BUILTIN, ReleaseContext
from forge_release.evidence import latest, require_local
from forge_release.hosted_readiness import PrerequisiteError
from forge_release.milestones import historical
from forge_release.preflight import preflight
from forge_release.provider import GitHub, request
from forge_release.qualification import qualification_plan
from forge_release.release_assets import tag_commit


def snapshot(context: ReleaseContext, provider: GitHub, releases: list[Record]) -> Record:
    """Keep immutable execution history distinct from fresh validation authority."""
    plan = context.describe()
    repo = context.repository
    scope = repo + "@" + context.version
    builtin = context.contract_source == BUILTIN
    qualification = historical("qualification", plan)
    integrated = historical("integration", plan)
    certified = historical("certification", plan)
    publication = latest("publication", repo) if builtin else latest("product-publication", scope)
    verified = latest("product-verified", scope) if not builtin else {}
    if builtin and publication.get("version") != context.version:
        publication = {}
    result: Record = {
        "checkout qualification": "REQUIRED",
        "historical qualification": "UNKNOWN",
        "integration": "UNKNOWN",
        "publication": publication.get("publication", publication.get("publish", "UNKNOWN")),
        "certification": certified.get("state", publication.get("certify", "PENDING")),
        "workflow readiness": "UNKNOWN",
        "completed": False,
        "action": "Inspect release",
        "recovery": publication.get("recovery", ""),
    }
    try:
        require_local(repo, context.revision)
        result["checkout qualification"] = "VERIFIED"
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    historical_plan = (certified or integrated or qualification).get("plan", {})
    released = (
        historical_plan.get("revision")
        or verified.get("tag_revision")
        or publication.get("revision")
    )
    if historical_plan and released:
        result["historical qualification"] = "VERIFIED @ " + released[:12]
    if not released and publication:
        released = publication.get("plan", {}).get("revision")
    if released:
        result["release revision"] = released
    matches = [
        r
        for r in releases
        if r["tag_name"] == plan["tag"] and not r.get("draft") and r.get("published_at")
    ]
    try:
        head = provider.branch_revision(plan["target"])
        result["target revision"] = head
        revision = released or context.revision
        merged = (
            head == revision
            or request(f"{provider.base}/compare/{revision}...{head}")["status"] == "ahead"
        )
        result["integration"] = "VERIFIED" if merged else "NOT INTEGRATED"
        if published_error := publication.get("error"):
            result["recovery"] = sanitize(str(published_error))
            return result
        if len(matches) == 1 and released and tag_commit(provider, plan["tag"]) == released:
            if builtin:
                complete = (
                    publication.get("publish") == "verified"
                    and publication.get("certify") == "verified"
                    and publication.get("state") == "verified"
                )
                published = publication.get("publish") == "verified"
            else:
                identity = provider.identity()
                if historical_plan and (
                    identity["id"] != historical_plan["repository_id"]
                    or identity["owner"]["id"] != historical_plan["owner_id"]
                ):
                    raise ValueError("Release tenant changed")
                published = (
                    verified.get("release_id") == matches[0]["id"]
                    and verified.get("tag_revision") == released
                )
                complete = (
                    published
                    and certified.get("state") == "verified"
                    and certified["binding"]["release_id"] == verified["release_id"]
                    and certified["binding"]["assets"] == verified["assets"]
                )
            if published:
                result.update(
                    publication="VERIFIED",
                    action="Resume release",
                    recovery="Inspect certification",
                )
                result["historical qualification"] = "VERIFIED @ " + released[:12]
                result["workflow readiness"] = "Published"
            if complete and merged:
                result.update(
                    completed=True, action="Release complete", certification="VERIFIED", recovery=""
                )
                return result
        if not builtin and not released and len(matches) == 1:
            if head == context.revision == tag_commit(provider, plan["tag"]):
                result.update(action="Resume release", recovery="Reconcile hosted evidence")
                return result
        if publication or matches:
            result["action"] = (
                "Resume release"
                if publication and context.revision == released
                else "Inspect release"
            )
            if not result["recovery"]:
                result["recovery"] = "Inspect the existing publication receipt"
            return result
        session = latest("release-session", scope, authenticated_only=True)
        if session.get("binding") == plan and session.get("state") in {
            "authorized",
            "pending",
            "failed",
            "conflict",
        }:
            result.update(action="Resume release", recovery="Recheck the saved release session")
            return result
        ready = preflight(
            provider, context.policy, context.source, context.revision, context=context
        )
        result["workflow readiness"] = "READY" if ready["execution_supported"] else "INCOMPLETE"
        if ready["execution_supported"]:
            evidence = qualification_plan(
                provider, context.policy, repo, context.source, context.revision, context=context
            )
            result["hosted qualification"] = {s["workflow"]: s["state"] for s in evidence["hosted"]}
            result["action"] = f"Release {context.version}"
    except PrerequisiteError as exc:
        result["action"] = "Review hosted prerequisites"
        result["workflow readiness"] = exc.finding["state"].upper()
        result["recovery"] = sanitize(str(exc))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        result["recovery"] = sanitize(str(exc))
    return result
