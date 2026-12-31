"""Resume certification without modifying published release assets."""

import argparse

from forge_core.ecosystem import Record
from forge_release.certification_service import reconcile_certification, successful_job
from forge_release.cli import version_tuple
from forge_release.evidence import record
from forge_release.operations import monitor, submit_workflow
from forge_release.provider import Provider
from forge_release.release_status import ReleaseStatus
from forge_release.workflow_identity import require_run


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
    require_run(
        original, number, "package-release.yml", "main",
        repository=args.repository, revision=published,
    )
    if original.get("status") != "completed":
        raise ValueError("Original package run does not match the published revision")
    if not successful_job(provider.jobs(number), "publish", number):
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
        require_run(
            previous, args.retry_run, args.workflow, "main", repository=args.repository
        )
        if (
            previous.get("status") != "completed"
            or previous.get("conclusion") != "failure"
            or not title.startswith(prefix)
        ):
            raise ValueError("Retry requires a failed recovery for this exact release")
        args.input.append(f"retry_run={args.retry_run}")
    prefix = f"Resume release / certification / {args.version} / {number} / "
    history = provider.history("resume-release.yml", original["created_at"])
    matching = []
    for row in history:
        if str(row.get("display_title", "")).startswith(prefix):
            require_run(row, row["id"], args.workflow, "main", repository=args.repository)
            matching.append(row)
    if matching:
        latest = max(matching, key=lambda row: int(row["id"]))
        if any(row.get("status") != "completed" for row in matching):
            raise ValueError("Recovery already active; watch the existing run")
        if any(row.get("conclusion") == "success" for row in matching):
            raise ValueError("Recovery already succeeded; inspect existing evidence")
        if latest["id"] != args.retry_run or any(
            row.get("conclusion") != "failure" for row in matching
        ):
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
        recovery = submission["run_id"]

        def observe() -> Record:
            run = provider.run(recovery)
            require_run(
                run,
                recovery,
                args.workflow,
                "main",
                repository=args.repository,
                revision=revision,
                title=f"{prefix}{args.retry_run or 'initial'} / {submission['request']}",
            )
            return run

        def verify() -> None:
            definition = provider.definition(".github/workflows/" + args.workflow, revision)
            if definition["definition_sha"] != submission["definition"]:
                raise ValueError("Recovery workflow differs from approval")
            if provider.revision("tags/v" + args.version) != published or not successful_job(
                provider.jobs(number), "publish", number
            ):
                raise ValueError("Original publication changed during recovery")

        checked = reconcile_certification(provider, recovery, ("rollout",), observe, verify)
        if checked["state"] != "verified":
            raise ValueError("Mismatched certification recovery receipt")
        record(
            "publication",
            args.repository,
            {
                "version": args.version,
                "revision": published,
                "run_id": number,
                "recovery_run": recovery,
                "certification_run": recovery,
                "request": submission["request"],
                "engine_revision": revision,
                "definition": submission["definition"],
                "state": "verified",
                "publish": "verified",
                "certify": "verified",
            },
        )
    return {**result, **observed, "certification": observed["state"]}
