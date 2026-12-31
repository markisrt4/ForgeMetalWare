"""Plan, execute and resume independent consumer gates before publication."""

import re
import subprocess
import tempfile
from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.candidate_assets import candidate_archive, materialize
from forge_release.consumer_sandbox import environment, qualify
from forge_release.contracts import local_file
from forge_release.evidence import fingerprint
from forge_release.hosted_readiness import PrerequisiteError
from forge_release.milestones import history, save_phase
from forge_release.provider import GitHub
from forge_release.session_progress import current, stage


def impact(provider: GitHub, plan: Record) -> Record:
    """Freeze producer archive, consumer heads and execution policies for authorization."""
    spec = plan["consumer_qualification"]
    runs = provider.runs(plan["source"], plan["revision"], spec["workflow"])
    number = next(
        (
            row["id"]
            for row in runs
            if row["status"] == "completed"
            and row["conclusion"] == "success"
            and row["event"] in ("push", "workflow_dispatch")
        ),
        None,
    )
    if number is None:
        raise PrerequisiteError(
            spec["workflow"], "missing", "Complete the producer candidate workflow and recheck"
        )
    archive = candidate_archive(provider, plan, number)
    registry = local_file(Path.cwd(), spec["registry"])
    consumers = []
    for item in spec["consumers"]:
        consumer = dict(item)
        if item["policy"] in ("required", "advisory"):
            key = item["repository"].split("/")[1]
            consumer["environment"] = environment(registry, key, plan)
            remote = GitHub(item["repository"])
            try:
                identity = remote.identity()
                revision = remote.branch_revision(item["branch"])
                if identity["owner"]["id"] != plan["owner_id"] or not re.fullmatch(
                    "[0-9a-f]{40}", revision
                ):
                    raise ValueError("Downstream identity mismatch")
                consumer.update(repository_id=identity["id"], revision=revision)
            except OSError:
                if item["policy"] == "required":
                    raise PrerequisiteError(
                        item["repository"], "unverifiable", "Verify consumer read access"
                    ) from None
                consumer["unavailable"] = True
        consumers.append(consumer)
    return {"candidate_archive": archive, "consumer_plan": consumers}


def binding(plan: Record) -> Record:
    """Exclude only orchestration progress such as the integration head and operation."""
    fields = (
        "repository",
        "repository_id",
        "owner_id",
        "revision",
        "source",
        "version",
        "contract_digest",
        "policy_fingerprint",
        "engine_version",
        "workflows",
        "consumer_plan",
        "candidate_archive",
        "consumer_qualification",
    )
    return {key: plan[key] for key in fields}


def require_evidence(plan: Record) -> Record:
    """Only authenticated observations for the approved cohort can permit a write."""
    receipt = history("downstream", plan)
    if not receipt or receipt["state"] != "verified" or receipt["binding"] != binding(plan):
        raise ValueError("Missing or stale downstream qualification")
    rows = receipt["results"]
    if len(rows) != len(plan["consumer_plan"]):
        raise ValueError("Incomplete downstream qualification")
    for item, row in zip(plan["consumer_plan"], rows, strict=True):
        allowed = {
            "required": {"verified"},
            "advisory": {"verified", "failed", "unavailable"},
            "deferred": {"deferred"},
            "ignored": {"ignored"},
        }
        if row["consumer"] != item or row["state"] not in allowed[item["policy"]]:
            raise ValueError("Required downstream qualification is incomplete")
    return {"assets": receipt["assets"], "consumers": rows}


def check_consumers(provider: GitHub, plan: Record) -> Record:
    """Checkpoint each result so a later interruption cannot repeat verified work."""
    progress = current.get()
    scope = binding(plan)
    previous = history("downstream", plan)
    if previous and previous["binding"] == scope:
        if previous["state"] == "verified":
            evidence = require_evidence(plan)
            if progress:
                for row in evidence["consumers"]:
                    item = row["consumer"]
                    seen = progress.consumers.rows.get(item["repository"], {}).get("state")
                    if seen in (None, "waiting"):
                        progress.consumers.update(
                            item, row["state"], reused=row["state"] == "verified"
                        )
            stage("Downstream qualification", "PASS")
            return evidence
    else:
        previous = {}
    stage("Downstream qualification")
    results: list[Record] = []
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "candidate"
        assets = materialize(provider, plan, target)["assets"]
        if previous and previous["assets"] != assets:
            raise ValueError("Candidate payload changed during recovery")
        for index, item in enumerate(plan["consumer_plan"]):
            state = item["policy"]
            old = previous.get("results", [])
            reused = False
            if (
                index < len(old)
                and old[index]["consumer"] == item
                and old[index]["state"] == "verified"
            ):
                state = "verified"
                reused = True
            elif item.get("unavailable"):
                state = "unavailable"
            elif state in ("required", "advisory"):
                if progress:
                    progress.consumers.update(item, "running")
                try:
                    state = "verified" if qualify(item, target) == 0 else "failed"
                except (OSError, subprocess.SubprocessError):
                    state = "unavailable"
            if progress:
                progress.consumers.update(item, state, reused=reused)
            results.append({"consumer": item, "state": state})
            blocked = item["policy"] == "required" and state != "verified"
            save_phase(
                "downstream",
                plan,
                binding=scope,
                assets=assets,
                results=results,
                state="failed" if blocked else "pending",
            )
            if blocked:
                stage("Downstream qualification", "FAIL")
                return {
                    "state": "failed",
                    "stage": item["repository"],
                    "consumers": results,
                    "recovery": (
                        f"Required gate {item['repository']} {state}. "
                        "Check consumer access, offline image and candidate compatibility, then repeat release."
                    ),
                }
    save_phase("downstream", plan, binding=scope, assets=assets, results=results, state="verified")
    stage("Downstream qualification", "PASS")
    return require_evidence(plan)


def dispatch_inputs(provider: GitHub, plan: Record) -> Record:
    """Revalidate remote identities and signed results immediately before dispatch."""
    if "consumer_qualification" not in plan:
        return {}
    if any(plan[key] != value for key, value in impact(provider, plan).items()):
        raise ValueError("Downstream inputs moved before publication")
    evidence = require_evidence(plan)
    return {
        "candidate_run": str(plan["candidate_archive"]["run_id"]),
        "candidate_digest": fingerprint(evidence["assets"]),
    }
