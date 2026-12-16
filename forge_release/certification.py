"""Resume and monitor exact-revision Forge CI consumer workflow runs."""

import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from urllib.parse import quote, urlencode

READ_ATTEMPTS = 4
REQUEST_TIMEOUT = 20
DISCOVERY_TIMEOUT = 180
MONITOR_TIMEOUT = 90 * 60
IDENTITY_TIMEOUT = 90
SEARCH_TIMEOUT = 300
PAGE_SIZE = 100
SEARCH_CAP = 1000


class MonitoringError(RuntimeError):
    """GitHub did not supply conclusive certification evidence."""


def github(
    endpoint: str, *, deadline: float, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Read JSON with bounded retries, or submit a dispatch at most once."""
    attempts = 1 if payload is not None else READ_ATTEMPTS
    error = "deadline expired"
    command = ["gh", "api", endpoint]
    if payload is not None:
        command.extend(("--method", "POST", "--input", "-"))
    for attempt in range(attempts):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            result = subprocess.run(
                command,
                input=json.dumps(payload) if payload is not None else None,
                capture_output=True,
                text=True,
                timeout=min(REQUEST_TIMEOUT, remaining),
                check=True,
            )
            if not result.stdout.strip() and payload is not None:
                return {}
            data = json.loads(result.stdout)
            if not isinstance(data, dict):
                raise TypeError("expected a GitHub API response object")
            return cast(dict[str, Any], data)
        except subprocess.CalledProcessError as exc:
            error = exc.stderr.strip() or f"gh exited with status {exc.returncode}"
        except (OSError, subprocess.TimeoutExpired, TypeError, ValueError) as exc:
            error = str(exc)
        if attempt + 1 < attempts:
            pause(deadline, 2**attempt)
    raise MonitoringError(f"{endpoint}: {error}")


def pause(deadline: float, seconds: float) -> None:
    """Sleep without exceeding the current phase's deadline."""
    time.sleep(max(0, min(seconds, deadline - time.monotonic())))


def github_time(value: datetime) -> str:
    """Format a GitHub run search timestamp at API resolution."""
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def workflow_history(
    endpoint: str, first: datetime, last: datetime, deadline: float
) -> list[dict[str, Any]]:
    """Page through run history, splitting windows that reach GitHub's search cap."""
    filters = {
        "branch": "main",
        "event": "workflow_dispatch",
        "created": f"{github_time(first)}..{github_time(last)}",
        "per_page": PAGE_SIZE,
    }

    def page(number: int) -> dict[str, Any]:
        query = urlencode(filters | {"page": number})
        return github(f"{endpoint}?{query}", deadline=deadline)

    initial = page(1)
    count = initial["total_count"]
    # Exactly 1,000 can also be a truncated result.
    if count >= SEARCH_CAP:
        midpoint = first + timedelta(seconds=int((last - first).total_seconds()) // 2)
        if midpoint <= first:
            raise MonitoringError("GitHub run search is saturated within one window")
        return workflow_history(endpoint, first, midpoint, deadline) + workflow_history(
            endpoint, midpoint + timedelta(seconds=1), last, deadline
        )
    runs: list[dict[str, Any]] = initial["workflow_runs"]
    for number in range(2, (count + PAGE_SIZE - 1) // PAGE_SIZE + 1):
        result = page(number)
        if result["total_count"] != count:
            raise MonitoringError("GitHub run history changed during pagination")
        runs.extend(result["workflow_runs"])
    if len({run["id"] for run in runs}) != count:
        raise MonitoringError("GitHub returned incomplete workflow history")
    return runs


@dataclass(frozen=True)
class Certification:
    """Trusted GitHub context shared by consumer certification workers."""

    owner: str
    central: str
    actor: str
    original_actor: str
    correlation: str

    @property
    def runs(self) -> str:
        """Return the endpoint for authoritative workflow run state."""
        return f"repos/{self.central}/actions/runs"

    @property
    def workflow(self) -> str:
        """Return the trusted workflow dispatch and history endpoint."""
        return f"repos/{self.central}/actions/workflows/ruff-quality.yml"

    def matches(self, run: dict[str, Any], title: str) -> bool:
        """Match the exact dispatch identity and an authorized workflow actor."""
        return (
            run.get("display_title") == title
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and isinstance(run.get("actor"), dict)
            and run["actor"].get("login") in {self.actor, self.original_actor}
        )


def select_run(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer a successful result and then the newest active run."""
    successful = [
        run
        for run in runs
        if run["status"] == "completed" and run["conclusion"] == "success"
    ]
    active = [run for run in runs if run["status"] != "completed"]
    return max(successful or active, key=lambda run: run["id"], default=None)


def dispatch(
    context: Certification,
    repo: str,
    branch: str,
    sha: str,
    request: str,
    title: str,
    previous_ids: set[int],
) -> int:
    """Dispatch once and reconcile an ambiguous response using the workflow listing."""
    start = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=5)
    deadline = time.monotonic() + DISCOVERY_TIMEOUT
    dispatch_error = "GitHub did not return a workflow run ID"
    try:
        result = github(
            f"{context.workflow}/dispatches",
            deadline=deadline,
            payload={
                "ref": "main",
                "return_run_details": True,
                "inputs": {
                    "repository": repo,
                    "branch": branch,
                    "expected_sha": sha,
                    "request_id": request,
                    "apply": "false",
                    "full_gate": "true",
                    "report_status": "true",
                },
            },
        )
    except MonitoringError as exc:
        dispatch_error = str(exc)
    else:
        run_id = result.get("workflow_run_id")
        if type(run_id) is int and run_id > 0:
            return run_id

    while time.monotonic() < deadline:
        try:
            runs = workflow_history(
                f"{context.workflow}/runs", start, datetime.now(UTC), deadline
            )
        except MonitoringError as exc:
            print(f"{repo}: discovery read failed: {exc}", file=sys.stderr)
        else:
            matches = [
                run
                for run in runs
                if run["id"] not in previous_ids and context.matches(run, title)
            ]
            if matches:
                return int(max(matches, key=lambda run: run["id"])["id"])
        pause(deadline, 3)
    raise MonitoringError(
        f"dispatch could not be confirmed ({dispatch_error}); "
        f"reconcile {request} before retrying"
    )


def monitor(context: Certification, run_id: int, title: str) -> str:
    """Read a terminal workflow conclusion and verify full-gate evidence for success."""
    deadline = time.monotonic() + MONITOR_TIMEOUT
    identity_deadline = min(deadline, time.monotonic() + IDENTITY_TIMEOUT)
    identity_verified = False
    delay = 1
    while time.monotonic() < deadline:
        try:
            run = github(f"{context.runs}/{run_id}", deadline=deadline)
        except MonitoringError as exc:
            print(f"Workflow {run_id}: monitoring read failed: {exc}", file=sys.stderr)
        else:
            if not context.matches(run, title):
                actor = run.get("actor")
                incomplete = (
                    not all(
                        run.get(key)
                        for key in ("display_title", "event", "head_branch")
                    )
                    or not isinstance(actor, dict)
                    or not actor.get("login")
                )
                reason = "incomplete metadata" if incomplete else "identity mismatch"
                if identity_verified or time.monotonic() >= identity_deadline:
                    raise MonitoringError(
                        f"workflow {run_id}: {reason}; verify dispatch identity "
                        "before resuming certification"
                    )
                pause(identity_deadline, delay)
                delay = min(delay * 2, 10)
                continue
            identity_verified = True
            if run["status"] == "completed":
                conclusion = run["conclusion"]
                if not conclusion:
                    raise MonitoringError(f"workflow {run_id} has no conclusion")
                if conclusion == "success":
                    attempt = f"{context.runs}/{run_id}/attempts/{run['run_attempt']}"
                    jobs = github(f"{attempt}/jobs?per_page=100", deadline=deadline)
                    outcomes = {job["name"]: job["conclusion"] for job in jobs["jobs"]}
                    if (
                        outcomes.get("gate") != "success"
                        or outcomes.get("report") != "success"
                        or outcomes.get("publish") != "skipped"
                    ):
                        raise MonitoringError(
                            f"workflow {run_id} lacks read-only full-gate evidence"
                        )
                return str(conclusion)
        pause(deadline, 30)
    raise MonitoringError(f"workflow {run_id} has no conclusion after 90 minutes")


def certify(
    context: Certification, repo: str, branch: str, history: list[dict[str, Any]]
) -> tuple[bool, str]:
    """Resolve and certify one consumer independently."""
    sha = "unknown"
    run_id = None
    try:
        revision = github(
            f"repos/{context.owner}/{repo}/commits/{quote(branch, safe='')}",
            deadline=time.monotonic() + REQUEST_TIMEOUT * READ_ATTEMPTS + 10,
        )
        sha = revision["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise MonitoringError(f"GitHub returned an invalid revision for {branch}")
        request = f"release-{context.correlation}-{repo}-{sha}"
        title = f"Forge CI / {repo} / {branch} / {sha} / {request}"
        matching = [run for run in history if context.matches(run, title)]
        existing = select_run(matching)
        if existing is None:
            prior_ids = {run["id"] for run in matching}
            run_id = dispatch(context, repo, branch, sha, request, title, prior_ids)
            source = "dispatched"
        else:
            run_id = int(existing["id"])
            source = "reused"
        outcome = monitor(context, run_id, title)
    except (MonitoringError, KeyError, TypeError, ValueError) as exc:
        status = f"{repo}@{sha}: monitoring unavailable (run {run_id or 'unknown'})"
        return False, f"{status}: {exc}"

    url = f"https://github.com/{context.central}/actions/runs/{run_id}"
    reference = f"[workflow {run_id}]({url})"
    if outcome == "success":
        return True, f"{repo}@{sha}: validation passed ({source} {reference})"
    return False, f"{repo}@{sha}: validation outcome {outcome} ({source} {reference})"


def certify_ordered(
    context: Certification,
    targets: list[tuple[str, str]],
    dependencies: dict[str, set[str]],
    history: list[dict[str, Any]],
) -> list[tuple[bool, str]]:
    """Run independent consumers concurrently and block descendants of failed gates."""
    pending = dict(targets)
    if len(pending) != len(targets) or any(
        deps - pending.keys() for deps in dependencies.values()
    ):
        raise ValueError("Invalid certification graph")
    outcomes: dict[str, tuple[bool, str]] = {}
    with ThreadPoolExecutor(max_workers=12) as workers:
        while pending:
            ready = [
                name
                for name in pending
                if dependencies.get(name, set()) <= outcomes.keys()
            ]
            if not ready:
                raise ValueError("Cyclic certification graph")
            jobs = {}
            for name in ready:
                branch = pending.pop(name)
                failed = sorted(
                    dep for dep in dependencies.get(name, set()) if not outcomes[dep][0]
                )
                if failed:
                    outcomes[name] = (False, f"{name}: blocked by {', '.join(failed)}")
                else:
                    jobs[name] = workers.submit(certify, context, name, branch, history)
            for name, job in jobs.items():
                outcomes[name] = job.result()
    return [outcomes[name] for name, _ in targets]


def main() -> int:
    """Write certification results in registry order."""
    rows = [line.split("\t") for line in sys.stdin.read().splitlines()]
    if (
        not rows
        or any(len(row) < 2 or not row[0] or not row[1] for row in rows)
        or len({row[0] for row in rows}) != len(rows)
    ):
        raise SystemExit("Empty, incomplete or duplicate certification targets")
    targets = [(row[0], row[1]) for row in rows]
    dependencies = {
        row[0]: set(row[3].split(",")) for row in rows if len(row) > 3 and row[3]
    }
    supplied_run = os.environ.get("FORGE_CI_CERTIFICATION_RUN_ID")
    correlation = supplied_run or os.environ["GITHUB_RUN_ID"]
    central = os.environ["GH_REPO"]
    actor = os.environ["FORGE_CI_ACTOR"]
    owner = sys.argv[1]
    if (
        not re.fullmatch(r"[0-9]+", correlation)
        or not central.startswith(f"{owner}/")
        or not actor
    ):
        raise SystemExit("Expected a valid certification run ID, repository and actor")
    deadline = time.monotonic() + SEARCH_TIMEOUT
    try:
        anchor_path = f"repos/{central}/actions/runs/{correlation}"
        anchor = github(anchor_path, deadline=deadline)
        if (
            anchor["head_branch"] != "main"
            or anchor["event"] != "workflow_dispatch"
            or anchor["path"]
            not in {
                ".github/workflows/package-release.yml",
                ".github/workflows/resume-release.yml",
            }
        ):
            raise MonitoringError("correlation ID must identify a release run on main")
        original_actor = anchor["actor"]["login"]
        context = Certification(owner, central, actor, original_actor, correlation)
        start = datetime.fromisoformat(anchor["created_at"])
        history = workflow_history(
            f"{context.workflow}/runs", start, datetime.now(UTC), deadline
        )
    except (MonitoringError, KeyError, TypeError, ValueError) as exc:
        results = [
            (False, f"{repo}: monitoring unavailable (run history): {exc}")
            for repo, _ in targets
        ]
    else:
        results = certify_ordered(context, targets, dependencies, history)
    report = "\n".join(
        ["### Consumer certification"] + [f"- {message}" for _, message in results]
    )
    print(report, flush=True)

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            print(report, file=summary)
    return int(not all(passed for passed, _ in results))


if __name__ == "__main__":
    raise SystemExit(main())
