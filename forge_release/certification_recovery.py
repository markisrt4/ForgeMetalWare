"""Resume certification without modifying published release assets."""

import argparse

from forge_core.ecosystem import Record
from forge_release.cli import version_tuple
from forge_release.evidence import record
from forge_release.operations import monitor, submit_workflow
from forge_release.provider import Provider
from forge_release.release_status import ReleaseStatus


def resume_certification(provider: Provider, args: argparse.Namespace, policy: Record) -> Record:
    """Bind recovery to the original published revision and current engine."""
    if args.repository != policy.get("distribution"):
        raise ValueError("Recovery requires the configured distribution repository")
    if not args.version or len(args.run) != 1 or args.run[0] < 1:
        raise ValueError("Supply --version and one original package --run")
    version_tuple(args.version)
    number = args.run[0]
    published = provider.revision("tags/v" + args.version)
    original = provider.run(number)
    if (
        original.get("id") != number
        or original.get("repository", {}).get("full_name") != args.repository
        or original.get("head_repository", {}).get("full_name") != args.repository
        or original.get("path") != ".github/workflows/package-release.yml"
        or original.get("event") != "workflow_dispatch"
        or original.get("head_branch") != "main"
        or original.get("head_sha") != published
        or original.get("status") != "completed"
    ):
        raise ValueError("Original package run does not match the published revision")
    if not any(
        job.get("name") == "publish" and job.get("conclusion") == "success"
        for job in provider.jobs(number)
    ):
        raise ValueError("Original publication job did not succeed")
    revision = provider.revision("main")
    if args.branch not in ("", "main") or args.revision not in ("", revision):
        raise ValueError("Recovery requires the current main revision")
    if args.input or args.workflow:
        raise ValueError("Certification recovery inputs are fixed")
    args.branch, args.revision = "main", revision
    args.workflow = "resume-release.yml"
    args.input = [
        f"version={args.version}",
        f"certification_run_id={number}",
        "certification_only=true",
    ]
    if args.retry_run is not None:
        previous = provider.run(args.retry_run)
        title = previous.get("display_title", "")
        prefix = f"Resume release / certification / {args.version} / {number} / "
        if (
            args.retry_run <= 0
            or previous.get("id") != args.retry_run
            or previous.get("repository", {}).get("full_name") != args.repository
            or previous.get("head_repository", {}).get("full_name") != args.repository
            or previous.get("path") != ".github/workflows/resume-release.yml"
            or previous.get("event") != "workflow_dispatch"
            or previous.get("head_branch") != "main"
            or previous.get("status") != "completed"
            or previous.get("conclusion") != "failure"
            or not title.startswith(prefix)
        ):
            raise ValueError("Retry requires a failed recovery for this exact release")
        args.input.append(f"retry_run={args.retry_run}")
    prefix = f"Resume release / certification / {args.version} / {number} / "
    history = provider.history("resume-release.yml", original["created_at"])
    matching = [
        row
        for row in history
        if str(row.get("display_title", "")).startswith(prefix)
        and row.get("repository", {}).get("full_name") == args.repository
        and row.get("head_repository", {}).get("full_name") == args.repository
        and row.get("path") == ".github/workflows/resume-release.yml"
        and row.get("event") == "workflow_dispatch"
        and row.get("head_branch") == "main"
    ]
    if matching:
        latest = max(matching, key=lambda row: int(row["id"]))
        if any(row.get("status") != "completed" for row in matching):
            raise ValueError("Recovery already active; watch the existing run")
        if any(row.get("conclusion") == "success" for row in matching):
            raise ValueError("Recovery already succeeded; inspect existing evidence")
        if latest["id"] != args.retry_run:
            raise ValueError("Retry requires --retry-run for the latest failed recovery")
    submission = submit_workflow(provider, args)
    result = dict(submission, publication="succeeded", original_run=number)
    if args.retry_run is not None:
        result["retry_run"] = args.retry_run
    if submission["state"] != "confirmed":
        return result
    display = ReleaseStatus.create(args.json, args.repository, revision, args.version)
    observed = monitor(
        provider,
        args.repository,
        [submission["run_id"]],
        revision,
        args.timeout,
        args.json,
        display=display,
        original_run=number,
        include_recovery=True,
    )
    if observed["state"] == "verified":
        run = provider.run(submission["run_id"])
        if (
            run["path"] != ".github/workflows/resume-release.yml"
            or run["head_branch"] != "main"
            or run["head_sha"] != revision
            or run["repository"]["full_name"] != args.repository
            or run["conclusion"] != "success"
            or not run["display_title"].startswith(prefix)
            or not run["display_title"].endswith(" / " + submission["request"])
        ):
            raise ValueError("Mismatched certification recovery receipt")
        record(
            "publication",
            args.repository,
            {
                "version": args.version,
                "revision": published,
                "run_id": number,
                "recovery_run": submission["run_id"],
                "state": "verified",
                "publish": "verified",
                "certify": "verified",
            },
        )
    return {**result, **observed, "certification": observed["state"]}
