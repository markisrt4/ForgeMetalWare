"""Guard hosted mutations and exact-revision workflow observations."""

import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from forge_core.ecosystem import Record
from forge_core.live_report import LiveReport, StageEvent
from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import SubmissionState, submit
from forge_release.evidence import database, fingerprint, record, require_local, tooling
from forge_release.provider import Provider, dispatch_inputs


class ApprovalRequired(ValueError):
    """The caller must review and approve this exact operation."""

    def __init__(self, message: str, token: str = "") -> None:
        super().__init__(message)
        self.token = token


def approval(args: argparse.Namespace, request: Record) -> str:
    """Display the exact challenge before any consequential action."""
    token = f"{args.action}:{args.repository}:{fingerprint(request)}"
    if args.approve != token:
        raise ApprovalRequired(
            f"Review {json.dumps(request, sort_keys=True)} and supply --approve {token}",
            token,
        )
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


def workflow_schema(provider: Provider, workflow: str, sha: str) -> Record:
    """Discover active dispatch capabilities at the requested revision."""
    matches = [
        w
        for w in provider.workflows()
        if w["path"] == ".github/workflows/" + workflow and w["state"] == "active"
    ]
    if len(matches) != 1:
        raise ValueError("Expected one active workflow filename")
    definition = provider.definition(matches[0]["path"], sha)
    if not definition["dispatchable"]:
        raise ValueError("Workflow does not accept dispatch")
    return definition


def submit_workflow(
    provider: Provider, args: argparse.Namespace, *, authorized_job: Record | None = None
) -> Record:
    """Reserve before dispatch and reconcile uncertain outcomes without retrying writes."""
    repo, sha = args.repository, args.revision
    if (
        not args.branch
        or not re.fullmatch("[a-f0-9]{40}", sha)
        or provider.revision(args.branch) != sha
    ):
        raise ValueError("Supply the exact current --branch and --revision")
    schema = workflow_schema(provider, args.workflow, sha)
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
        if "request_id" in values:
            values["request_id"] = correlation
        record("dispatch", repo, dict(operation, request=correlation, state="pending"))
        return provider.dispatch(args.workflow, args.branch, values)

    def find(correlation: str) -> list[int]:
        return [
            run["id"]
            for run in provider.runs(args.branch, sha, args.workflow)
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
    provider: Provider, repo: str, runs: list[int], revision: str, timeout: int, plain: bool
) -> Record:
    """Watch independently running jobs with bounded restartable polling."""
    if not runs or len(runs) > 100 or min(runs) < 1 or not 1 <= timeout <= 86400:
        raise ValueError("Supply 1–100 runs and timeout in 1–86400 seconds")
    record("watch", repo, {"repository": repo, "runs": runs, "revision": revision})
    start = time.monotonic()
    live = LiveReport(plain=plain, stages=[str(n) for n in runs], title=repo, show_pytest=False)
    finished: set[int] = set()
    try:
        with ThreadPoolExecutor(max_workers=6) as workers:
            while True:
                observations = list(workers.map(provider.run, runs))
                for number, run in zip(runs, observations, strict=True):
                    if (
                        run["id"] != number
                        or run["repository"]["full_name"] != repo
                        or (revision and run["head_sha"] != revision)
                    ):
                        raise ValueError("Run identity mismatch")
                    done = run["status"] == "completed"
                    outcome = (
                        "PASS" if run["conclusion"] == "success" else "FAIL" if done else "RUN"
                    )
                    if number not in finished:
                        live.stage(StageEvent(str(number), outcome, time.monotonic() - start))
                    if done:
                        finished.add(number)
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
                report = {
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
                record("monitor", repo, report)
                if complete or time.monotonic() - start >= timeout:
                    return report
                live.poll_keys()
                time.sleep(min(5, max(0, timeout - (time.monotonic() - start))))
    finally:
        live.close()
