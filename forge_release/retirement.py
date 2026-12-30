"""Approval-bound retirement of a certified, merged source branch."""

import argparse
import sqlite3
import subprocess
from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.discovery import ReleaseContext, git, resolve
from forge_release.evidence import checkout, latest
from forge_release.milestones import history
from forge_release.operations import approval
from forge_release.provider import GitHub, request
from forge_release.release_assets import tag_commit


def retirement_plan(
    provider: GitHub, context: ReleaseContext, *, allow_current: bool = False
) -> Record:
    """Recheck both refs, the protected branch policy and signed completion evidence."""
    root = Path.cwd()
    context.require_enrollment()
    context.recheck(root)
    if checkout(root) != context.revision:
        raise ValueError("Checkout moved")
    plan = context.describe()
    cert = history("certification", plan)
    if not plan.get("cleanup") or cert.get("state") != "verified":
        raise ValueError("Retirement requires policy permission and verified certification")
    approved = cert["plan"]
    source, target, sha = approved["source"], plan["target"], plan["revision"]
    identity = provider.identity()
    if (
        identity["id"] != approved["repository_id"]
        or identity["owner"]["id"] != approved["owner_id"]
        or source in {target, identity["default_branch"], "main", "master"}
        or not approved["source_eligible"]
    ):
        raise ValueError("Protected source or changed repository")
    scope = context.repository + "@" + context.version
    published = latest("product-verified", scope)
    if (
        published.get("tag_revision") != sha
        or published.get("release_id") != cert["binding"]["release_id"]
        or published.get("assets") != cert["binding"]["assets"]
        or tag_commit(provider, plan["tag"]) != sha
    ):
        raise ValueError("Publication evidence or release tag changed")
    releases = [item for item in provider.releases() if item["tag_name"] == plan["tag"]]
    if (
        len(releases) != 1
        or releases[0]["id"] != published["release_id"]
        or releases[0]["draft"]
        or not releases[0]["published_at"]
    ):
        raise ValueError("Published release changed")
    ref = "refs/heads/" + source
    worktrees = git(root, "worktree", "list", "--porcelain", "-z").split("\0")
    current = git(root, "symbolic-ref", "--quiet", "HEAD", optional=True)
    if "branch " + ref in worktrees and not (
        allow_current and current == ref and worktrees.count("branch " + ref) == 1
    ):
        raise ValueError(
            "Source is checked out. Switch all worktrees off the source before retirement"
        )
    local = git(root, "show-ref", "--verify", "--hash", ref, optional=True)
    if local and local != sha:
        raise ValueError("Local source changed")
    rows = [row for row in provider.branches() if row["name"] == source]
    if len(rows) > 1 or (
        rows and (rows[0].get("protected") is not False or rows[0]["commit"]["sha"] != sha)
    ):
        raise ValueError("Remote source protected or changed")
    head = provider.branch_revision(target)
    if head != sha and request(f"{provider.base}/compare/{sha}...{head}")["status"] != "ahead":
        raise ValueError("Source has unmerged commits")
    return {
        "repository": context.repository,
        "source": source,
        "revision": sha,
        "target": target,
        "target_revision": head,
        "policy": context.policy_fingerprint,
        "certification_run": cert["run_id"],
        "local": bool(local and plan["cleanup"]["local"]),
        "remote": bool(rows and plan["cleanup"]["remote"]),
    }


def retire(
    provider: GitHub, context: ReleaseContext, args: argparse.Namespace, *, automatic: bool = False
) -> Record:
    """Dry-run by default. Delete exact expected revisions only."""
    plan = retirement_plan(provider, context, allow_current=automatic)
    if not automatic:
        if not args.apply:
            return dict(plan, state="dry-run")
        approval(args, plan)
    root = Path.cwd()
    if automatic and git(root, "symbolic-ref", "--quiet", "HEAD", optional=True) == (
        "refs/heads/" + plan["source"]
    ):
        if not (plan["local"] or plan["remote"]):
            return dict(plan, state="retired")
        target_ref = "refs/heads/" + plan["target"]
        if (
            plan["target_revision"] != plan["revision"]
            or git(root, "show-ref", "--verify", "--hash", target_ref, optional=True)
            != plan["revision"]
        ):
            raise ValueError("Local target must match the certified revision before switching")
        if retirement_plan(provider, context, allow_current=True) != plan:
            raise ValueError("Retirement plan changed")
        subprocess.run(
            ["git", "switch", "--no-guess", plan["target"]],
            cwd=root,
            capture_output=True,
            check=True,
            timeout=15,
        )
        context = resolve(root, context.override, context.repository)
    if retirement_plan(provider, context) != plan:
        raise ValueError("Retirement plan changed")
    remote_deleted = False
    if plan["remote"]:
        if provider.branch_revision(plan["target"]) != plan["target_revision"]:
            raise ValueError("Target moved before retirement")
        provider.guarded_ref(plan["source"], plan["revision"], None)
        remote_deleted = True
    if plan["local"]:
        try:
            if provider.branch_revision(plan["target"]) != plan["target_revision"]:
                raise ValueError("Target moved before local retirement")
            if "branch refs/heads/" + plan["source"] in git(
                root, "worktree", "list", "--porcelain", "-z"
            ).split("\0"):
                raise ValueError("Source became checked out")
            delete_local(plan)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if not remote_deleted:
                raise
            return dict(
                plan,
                state="partial",
                remote_deleted=True,
                local_deleted=False,
                maintenance_warning=f"{exc}. Review forge-release retire --dry-run",
            )
    return dict(plan, state="retired")


def delete_local(plan: Record) -> None:
    """Delete only the approved local revision."""
    subprocess.run(
        [
            "git",
            "update-ref",
            "--no-deref",
            "-d",
            "refs/heads/" + plan["source"],
            plan["revision"],
        ],
        capture_output=True,
        check=True,
        timeout=15,
    )


def automatic_cleanup(
    provider: GitHub, context: ReleaseContext, args: argparse.Namespace, result: Record
) -> Record:
    """Never turn an already certified release into a failure."""
    if (
        result.get("certification") == "verified"
        and context.contract["retirement"] == "after-certification"
        and args.approve
        and args.approve == result.get("release_approval")
    ):
        try:
            result["retirement"] = retire(provider, context, args, automatic=True)
            if result["retirement"].get("maintenance_warning"):
                result["maintenance_warning"] = result["retirement"]["maintenance_warning"]
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as exc:
            result["maintenance_warning"] = f"{exc}. Review forge-release retire --dry-run"
    return result
