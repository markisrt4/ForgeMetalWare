"""Guard hosted mutations and exact-revision workflow observations."""

import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext

from forge_core.ecosystem import Record
from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import SubmissionState, submit
from forge_release.consumer_progress import ConsumerProgress, certification_anchor
from forge_release.consumer_view import relation
from forge_release.evidence import database, fingerprint, record, require_local, tooling
from forge_release.provider import Provider, dispatch_inputs
from forge_release.release_status import ReleaseStatus


class ApprovalRequired(ValueError):
    """The caller must review and approve this exact operation."""

    def __init__(self, message: str, token: str = "") -> None:
        super().__init__(message)
        self.token = token
        self.plan = ""
        self.routine_release = False


def authorization(action: str, repository: str, request: Record) -> str:
    """Bind approval and subsequent reconciliation to identical canonical inputs."""
    return f"{action}:{repository}:{fingerprint(request)}"


def approval(args: argparse.Namespace, request: Record) -> str:
    """Display the exact challenge before any consequential action."""
    token = authorization(args.action, args.repository, request)
    if args.approve != token:
        challenge = ApprovalRequired(
            f"Review {json.dumps(request, sort_keys=True)} and supply --approve {token}",
            token,
        )
        challenge.routine_release = (
            args.action == "release"
            and request.get("operation") == "release"
            and request.get("publish") is True
            and request.get("revision") == getattr(args, "revision", None)
            and request.get("source") == getattr(args, "branch", None)
            and bool(request.get("target_revision"))
        )
        if args.action in {"release", "prepare-release"}:
            steps = [
                "Verify local qualification",
                *request.get("qualification", []),
                f"Fast-forward {request.get('target')} from {request.get('target_revision')}",
            ]
            if request.get("certification", {}).get("inputs"):
                if request.get("operation") == "certify-existing":
                    steps = ["Verify existing publication assets"]
                else:
                    steps.append("Publish and verify " + request["tag"])
                steps.append("Certify via " + request["certification"]["workflow"])
            elif request.get("publish"):
                steps.extend(
                    [
                        "Publish immutable package",
                        "Synchronize consumer pins",
                        "Certify enrolled consumers",
                    ]
                )
            if request.get("cleanup") and request.get("operation") == "release":
                steps.append(
                    f"Retire {request['source']} after certification if safe: {request['cleanup']}"
                )
            identity = ""
            if "policy_fingerprint" in request:
                identity = (
                    f"Profile {request['profile']} | Engine {request['distribution']} "
                    f"{request['engine_version']}\n"
                    f"Contract {request['contract_source']} | Policy {request['policy_fingerprint']}\n"
                )
            if "hosted" in request:
                hosted = request["hosted"]
                identity += f"Operator {hosted['operator']} | Target protected {hosted['branch']['protected']}\n"
                if "distribution" in hosted:
                    identity += f"Public distribution {hosted['distribution']['repository']}\n"
            if "workflows" in request:
                publication = request["publication"]["workflow"]
                identity += (
                    f"Tag {request['tag']} | Contract digest {request['contract_digest']}\n"
                    f"{publication} @ {request['workflows'][publication]['definition_sha']}\n"
                )
            challenge.plan = (
                f"{identity}"
                f"{args.repository} v{request.get('version')}\n"
                f"Source {request.get('source')} @ {request.get('revision')}\n"
                + "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1))
            )
        if args.action == "prepare-candidate" or request.get("operation") == "reconcile":
            challenge.plan = json.dumps(request, indent=2, sort_keys=True)
        if args.action == "resume-certification":
            challenge.plan = (
                f"Recover certification for {args.repository} v{args.version} "
                f"from publication {args.run[0]} | Retry {args.retry_run or 'none'}\n"
                f"{request['workflow']} @ {request['revision']} | {request['definition']}"
            )
        if args.action == "configure-profile":
            challenge.plan = f"Enroll {args.repository} in {request['profile']} using {request['distribution']}\nTarget {request['target']} | Gates {request['qualification']}\nWrite {request['path']}"
        if args.action == "publish-only":
            workflow = request["publication"]["workflow"]
            challenge.plan = (
                f"Publish {args.repository} {request['tag']} from {request['target']} @ {request['revision']}\n"
                f"{workflow} @ {request['workflows'][workflow]['definition_sha']}\n"
                f"Verify {', '.join(a['file'] for a in request['artifacts'])}\n"
                f"Policy {request['policy_fingerprint']} | Certification pending"
            )
            if request.get("retry_run"):
                challenge.plan += f"\nRetry failed authorization from run {request['retry_run']}"
        if "consumer_plan" in request:
            archive = request["candidate_archive"]
            challenge.plan += f"\nCandidate run {archive['run_id']} | {archive['digest']}"
            for item in request["consumer_plan"]:
                image = item.get("environment", {}).get("image", "")
                challenge.plan += (
                    f"\n{item['policy']} | {item['repository']} "
                    f"@ {item.get('revision', item['branch'])} {image}\n  {relation(item)}"
                )
        raise challenge
    return token


def gate(
    provider: Provider, number: int, repo: str, sha: str, branch: str, workflow: str
) -> Record:
    """Bind successful evidence to the requested repository, ref and definition."""
    run = provider.run(number)
    if (
        run.get("id") != number
        or run.get("repository", {}).get("full_name") != repo
        or run.get("head_sha") != sha
        or run.get("head_branch") != branch
        or run.get("head_repository", {}).get("full_name") != repo
        or run.get("path") != ".github/workflows/" + workflow
        or run.get("conclusion") != "success"
        or run.get("status") != "completed"
        or run.get("event") not in {"push", "workflow_dispatch"}
    ):
        raise ValueError("Hosted qualification does not match the exact candidate")
    return run


def active_workflow(inventory: list[Record], workflow: str) -> Record:
    """Require a unique active workflow by exact path."""
    matches = [
        w
        for w in inventory
        if w["path"] == ".github/workflows/" + workflow and w["state"] == "active"
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected one active workflow filename for {workflow}")
    return matches[0]


def workflow_schema(
    provider: Provider, workflow: str, sha: str, *, approved: Record | None = None
) -> Record:
    """Discover active dispatch capabilities at the requested revision."""
    entry = active_workflow(provider.workflows(), workflow)
    definition = provider.definition(entry["path"], sha)
    if approved is not None and (
        entry["id"] != approved["id"] or definition["definition_sha"] != approved["definition_sha"]
    ):
        raise ValueError("Workflow changed after approval")
    if not definition["dispatchable"]:
        raise ValueError("Workflow does not accept dispatch")
    return definition


def submit_workflow(
    provider: Provider,
    args: argparse.Namespace,
    *,
    authorized_job: Record | None = None,
    approved_workflow: Record | None = None,
    published_revision: str | None = None,
) -> Record:
    """Reserve before dispatch and reconcile uncertain outcomes without retrying writes."""
    repo, sha = args.repository, args.revision
    if (
        not args.branch
        or not re.fullmatch("[a-f0-9]{40}", sha)
        or provider.revision(args.branch) != sha
    ):
        raise ValueError("Supply the exact current --branch and --revision")
    schema = workflow_schema(provider, args.workflow, sha, approved=approved_workflow)
    if str(schema.get("run_name", "")).startswith(
        ("Forge publication / ", "Forge certification / ")
    ):
        raise ValueError("Use publish-only for product publication")
    inputs = {}
    for pair in args.input:
        name, separator, value = pair.partition("=")
        if not separator or name in inputs or name == "request_id":
            raise ValueError("Expected unique --input NAME=VALUE")
        inputs[name] = value
    if args.workflow == "package-release.yml":
        require_local(repo, sha)
        if args.branch != "main":
            raise ValueError("Package qualification requires main")
        inputs.update(publish="false", expected_sha=sha)
    rules = schema["inputs"]
    if "request_id" in rules:
        inputs["request_id"] = "reserved"
    if "expected_sha" in rules:
        if inputs.get("expected_sha", sha) != sha:
            raise ValueError("Expected revision differs from dispatch revision")
        inputs["expected_sha"] = sha
    values = dispatch_inputs(rules, inputs)
    remote = provider.identity()
    operation = {
        "branch": args.branch,
        "revision": sha,
        "workflow": args.workflow,
        "definition": schema["definition_sha"],
        "inputs": fingerprint(values),
    }
    if authorized_job is None:
        approval(args, operation)
    elif (
        authorized_job["repository"] != repo
        or authorized_job["revision"] != sha
        or authorized_job["workflow"] != args.workflow
        or authorized_job["branch"] != args.branch
        or "platform_revision" not in values
    ):
        raise ValueError("Consumer approval mismatch")
    key = ExecutionKey("workflow", remote["owner"]["id"], remote["id"], sha, fingerprint(operation))

    def send(correlation: str) -> int:
        if approved_workflow is not None and provider.revision(args.branch) != sha:
            raise ValueError("Qualification source moved before dispatch")
        if "request_id" in values:
            values["request_id"] = correlation
        if published_revision is not None:
            if (
                args.action != "resume-certification"
                or args.workflow != "resume-release.yml"
                or provider.revision(args.branch) != sha
                or provider.revision("tags/v" + args.version) != published_revision
            ):
                raise ValueError("Recovery identity changed before dispatch")
            record(
                "certification-request",
                f"{repo}@{args.version}/{args.run[0]}",
                {
                    "operation": operation,
                    "approval": args.approve,
                    "request": correlation,
                    "retry_run": args.retry_run,
                    "published_revision": published_revision,
                    "owner_id": key.installation_id,
                    "repository_id": key.repository_id,
                },
            )
        record("dispatch", repo, dict(operation, request=correlation, state="pending"))
        return provider.dispatch(args.workflow, args.branch, values)

    def find(correlation: str) -> list[int]:
        from forge_release.workflow_identity import recovery_runs, require_run

        rows = recovery_runs(provider, args.branch, sha, args.workflow)
        if getattr(args, "action", "") == "resume-certification":
            title = (
                f"Resume release / certification / {args.version} / {args.run[0]} / "
                f"{args.retry_run or 'initial'} / {correlation}"
            )
            matches = []
            for row in rows:
                if row.get("display_title") == title:
                    require_run(
                        row,
                        row["id"],
                        args.workflow,
                        args.branch,
                        repository=repo,
                        repository_id=remote["id"],
                        revision=sha,
                        title=title,
                    )
                    matches.append(row["id"])
            return matches
        return [
            run["id"]
            for run in rows
            if correlation in run.get("display_title", "")
            and run["head_sha"] == sha
            and run["head_repository"]["id"] == remote["id"]
            and run["event"] == "workflow_dispatch"
        ]

    with closing(database()) as db:
        result = submit(SQLiteExecutionStore(db), key, send, find)
    report = dict(
        operation,
        request=result.correlation,
        run_id=result.run_id,
        state=result.state.value,
        tooling=tooling(),
    )
    record("dispatch", repo, report)
    if result.state is SubmissionState.CONFIRMED:
        record("watch", repo, {"repository": repo, "runs": [result.run_id], "revision": sha})
    return report


def monitor(
    provider: Provider,
    repo: str,
    runs: list[int],
    revision: str,
    timeout: int,
    plain: bool,
    *,
    display: ReleaseStatus | None = None,
    original_run: int | None = None,
    include_recovery: bool = False,
) -> Record:
    """Keep the legacy plain report separate from resumable session metadata."""
    if not runs or len(runs) > 100 or min(runs) < 1 or not 1 <= timeout <= 86400:
        raise ValueError("Supply 1–100 runs and timeout in 1–86400 seconds")
    watch: Record = {"repository": repo, "runs": runs, "revision": revision}
    if original_run is not None:
        watch["original_run"] = original_run
    record("watch", repo, watch)
    start = time.monotonic()
    display = display or ReleaseStatus.create(plain, repo, revision)
    with (
        display.watching() if display else nullcontext(),
        ThreadPoolExecutor(max_workers=6) as workers,
    ):
        scopes: dict[int, ConsumerProgress] = {}
        while True:
            observations = list(workers.map(provider.run, runs))
            for number, run in zip(runs, observations, strict=True):
                if (
                    run["id"] != number
                    or run["repository"]["full_name"] != repo
                    or (revision and run["head_sha"] != revision)
                ):
                    raise ValueError("Run identity mismatch")
            complete = all(r["status"] == "completed" for r in observations)
            state = (
                (
                    "verified"
                    if all(r["conclusion"] == "success" for r in observations)
                    else "failed"
                )
                if complete
                else "pending"
            )
            report: Record = {
                "state": state,
                "elapsed": int(time.monotonic() - start),
                "runs": [
                    {
                        k: r.get(k)
                        for k in (
                            "id",
                            "head_sha",
                            "path",
                            "status",
                            "conclusion",
                            "run_attempt",
                            "html_url",
                        )
                    }
                    for r in observations
                ],
            }
            if original_run is not None:
                report["original_run"] = original_run
            if state == "failed":
                report["recovery"] = "Inspect the failed job and attempt before retrying."
            elif state == "pending":
                report["recovery"] = "Use forge-release resume with the same repository."
            if display:
                display.observe(provider, observations)
                if state == "failed" and display.active_phase:
                    display.mark(display.active_phase, "FAIL")
            for index, observed in enumerate(observations):
                anchor = certification_anchor(observed, original_run)
                if anchor is None:
                    continue
                scope = scopes.setdefault(anchor, ConsumerProgress(repo))
                scope.observe_consumers(
                    provider,
                    anchor,
                    anchor=observed if anchor == observed["id"] else None,
                    complete=observed["status"] == "completed",
                    revision=observed.get("head_sha") or revision,
                )
                if display:
                    display.coverage = scope
                    display.scopes = scopes.copy()
                coverage = scope.coverage()
                if plain and not include_recovery:
                    report["runs"][index]["certification_progress"] = coverage
                else:
                    report["certification_progress"] = coverage
                if scope.consumers:
                    report["consumers"] = {
                        name: {k: row.get(k) for k in ("id", "run_attempt", "status", "conclusion")}
                        for name, row in scope.consumers.items()
                    }
            if len(scopes) > 1:
                report["certification_progress_by_run"] = {
                    str(number): scope.coverage() for number, scope in scopes.items()
                }
            record("monitor", repo, report)
            if complete or time.monotonic() - start >= timeout:
                if plain and not include_recovery:
                    return {key: report[key] for key in ("state", "elapsed", "runs")}
                return report
            time.sleep(min(5, max(0, timeout - (time.monotonic() - start))))
