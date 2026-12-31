"""Resume certification without modifying published release assets."""

import argparse
from contextlib import closing

from forge_core.ecosystem import Record
from forge_core.persistence import ExecutionKey, ExecutionTenant
from forge_core.recovery import RecoveryState, reconcile
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_release.certification_service import reconcile_certification, successful_job
from forge_release.cli import version_tuple
from forge_release.evidence import database, fingerprint, latest, record
from forge_release.operations import authorization, monitor, submit_workflow
from forge_release.provider import Provider
from forge_release.release_status import ReleaseStatus
from forge_release.workflow_identity import require_run


def reattach(
    provider: Provider, repo: str, saved: Record, matching: list[Record], prefix: str
) -> Record:
    """Only reconcile a signed request with its original tenant and reservation."""
    operation = saved["operation"]
    token = saved["request"]
    identity = provider.identity()
    if (
        identity["id"] != saved["repository_id"]
        or identity["owner"]["id"] != saved["owner_id"]
        or saved["approval"] != authorization("resume-certification", repo, operation)
    ):
        raise ValueError("Recovery approval or tenant changed")
    key = ExecutionKey(
        "workflow",
        saved["owner_id"],
        saved["repository_id"],
        operation["revision"],
        fingerprint(operation),
    )
    title = f"{prefix}{saved['retry_run'] or 'initial'} / {token}"
    rows = [row for row in matching if row["display_title"] == title]
    if len(rows) > 1 or any(
        row["display_title"] != title
        and (row["status"] != "completed" or row["conclusion"] != "failure")
        for row in matching
    ):
        raise ValueError("Conflicting certification history")
    for row in rows:
        require_run(
            row,
            row["id"],
            operation["workflow"],
            operation["branch"],
            repository=repo,
            repository_id=key.repository_id,
            owner_id=key.installation_id,
            revision=key.sha,
            title=title,
        )
    with closing(database()) as db:
        store = SQLiteExecutionStore(db)
        prior = store.related(key)
        if len(prior) != 1 or prior[0][:2] != (key, token):
            raise ValueError("Missing or ambiguous recovery reservation")
        tenant = ExecutionTenant(key.capability, key.installation_id, key.repository_id)
        result = reconcile(store, tenant, token, lambda _: [row["id"] for row in rows])
    if result.state == RecoveryState.CONFLICT or (rows and result.run_id != rows[0]["id"]):
        raise ValueError("Recovery receipt differs from hosted history")
    return dict(
        operation,
        request=token,
        run_id=result.run_id,
        state="confirmed" if result.run_id is not None else "pending",
    )


def resume_certification(provider: Provider, args: argparse.Namespace, policy: Record) -> Record:
    """Bind recovery to the original published revision and current engine."""
    if args.repository != policy.get("distribution"):
        raise ValueError("Recovery requires the configured distribution repository")
    if not args.version or len(args.run) != 1 or args.run[0] < 1:
        raise ValueError("Supply --version and one original package --run")
    version_tuple(args.version)
    number = args.run[0]
    published = provider.revision("tags/v" + args.version)
    if getattr(args, "_recovered_profile", False):
        from forge_core.ecosystem import profile
        from forge_release.profile_recovery import recover_profile, release_bindings

        bindings = release_bindings(args.repository, args.version)
        recover_profile(
            args.repository,
            [b for b in bindings if b["revision"] == published],
            args.profile,
            interactive=False,
        )
        if profile(args.profile) != policy:
            raise ValueError("Recovery policy changed")
    original = provider.run(number)
    require_run(
        original,
        number,
        "package-release.yml",
        "main",
        repository=args.repository,
        revision=published,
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
    args = argparse.Namespace(**vars(args))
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
        require_run(previous, args.retry_run, args.workflow, "main", repository=args.repository)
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
    saved = latest("certification-request", f"{args.repository}@{args.version}/{number}")
    if saved and saved["published_revision"] != published:
        raise ValueError("Original publication changed after recovery approval")
    if saved and args.retry_run in (None, saved["retry_run"]):
        submission = reattach(provider, args.repository, saved, matching, prefix)
        revision = submission["revision"]
        args.retry_run = saved["retry_run"]
    else:
        if matching:
            newest = max(matching, key=lambda row: int(row["id"]))
            if any(row.get("status") != "completed" for row in matching):
                raise ValueError("Recovery already active; watch the existing run")
            if any(row.get("conclusion") == "success" for row in matching):
                raise ValueError("Recovery already succeeded; inspect existing evidence")
            if newest["id"] != args.retry_run or any(
                row.get("conclusion") != "failure" for row in matching
            ):
                raise ValueError("Retry requires --retry-run for the latest failed recovery")
        if saved:
            previous_request = reattach(provider, args.repository, saved, matching, prefix)
            if not matching or previous_request["run_id"] != args.retry_run:
                raise ValueError("Retry requires the latest confirmed recovery receipt")
        submission = submit_workflow(provider, args, published_revision=published)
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
