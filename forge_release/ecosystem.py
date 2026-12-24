"""Inspect registered siblings and bind consumer qualification to exact revisions."""

import argparse
import io
import re
import tempfile
import time
import tomllib
import zipfile
from pathlib import Path

from forge_core.ecosystem import Record, contract, requirements
from forge_core.platform import activate, diagnostics, resolve, snapshot
from forge_release.evidence import checkout, latest, record, require_local
from forge_release.onboarding_release import verify_release
from forge_release.operations import approval, gate, submit_workflow
from forge_release.provider import GitHub, Provider
from forge_release.registry import order


def inventory(policy: Record, root: Path, discover: bool = False) -> dict[str, Record]:
    """Merge explicit inventory with legacy enrollment and optional discovery."""
    result: dict[str, Record] = {}
    if "registry" in policy:
        registry = tomllib.loads((root / policy["registry"]).read_text())
        for name, entry in registry["repositories"].items():
            result[name] = {
                "branch": entry.get("release", {}).get("branch", "main"),
                "dependencies": registry.get("release_dependencies", {}).get(name, []),
                "legacy": True,
                "enabled": bool(entry.get("release")),
            }
    result.update(policy.get("repositories", {}))
    if discover and policy.get("discovery") == "organization":
        for repo in GitHub(policy["distribution"]).repositories(policy["owner"]):
            result.setdefault(repo["name"], {"branch": repo["default_branch"], "discovered": True})
    for name in result:
        if not re.fullmatch(r"[\w-][\w.-]*", name):
            raise ValueError("Invalid repository name")
    return result


def overview(policy: Record, root: Path, hosted: bool) -> Record:
    """Separate local evidence from remote observations and unknown coverage."""
    state = snapshot()
    rows: Record = {}
    for name, entry in inventory(policy, root, hosted).items():
        path = root.parent / name
        row = dict(
            entry,
            compatibility="unknown",
            migration="unknown",
            certification=latest("certification", name) or {"state": "unknown"},
        )
        if path.is_dir() and not path.is_symlink():
            row.update(diagnostics(path))
            row["migration"] = (
                "legacy"
                if row["legacy"]
                else "reported"
                if (path / "forge.toml").exists()
                else "unknown"
            )
            try:
                limits = contract(path, policy)
                row["resolved"] = resolve(state, limits)["version"]
                row["compatibility"] = "verified" if (path / "forge.toml").exists() else "unknown"
            except (ValueError, KeyError, TypeError):
                row["compatibility"] = "incompatible"
        if hosted:
            provider = GitHub(f"{policy['owner']}/{name}")
            branch = entry.get("branch", "main")
            try:
                sha = provider.revision(branch)
                row["revision"] = sha
                row["workflow"] = provider.runs(branch, sha, "")[:1]
                row["releases"] = [r["tag_name"] for r in provider.releases()[:3]]
                if row["certification"].get("revision", sha) != sha:
                    row["certification"]["state"] = "stale"
            except OSError as exc:
                row["hosted_error"] = str(exc)
        rows[name] = row
    return {"ecosystem": policy["name"], "platform": state, "repositories": rows}


def verify_artifact(provider: Provider, number: int, platform: str, consumer: str) -> Record:
    """Bind consumer, engine, workflow and package evidence without extracting arbitrary paths."""
    from forge_release.cli import verify_candidate, version_tuple

    attempt = provider.run(number)["run_attempt"]
    name = f"forge-evidence-{platform}-{consumer}-{attempt}"
    matches = [a for a in provider.artifacts(number) if a["name"] == name and not a["expired"]]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous consumer evidence")
    data = provider.download(matches[0])
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive, tempfile.TemporaryDirectory() as work:
            root = Path(work)
            if (
                len(set(archive.namelist())) != len(archive.namelist())
                or sum(item.file_size for item in archive.infolist()) > 200_000_000
            ):
                raise ValueError("Unsafe consumer evidence archive")
            version = archive.read("VERSION").decode().strip()
            version_tuple(version)
            workflow = archive.read("WORKFLOW").decode().strip()
            if archive.read("CONSUMER").decode().strip() != consumer or not re.fullmatch(
                "[0-9a-f]{40}", workflow
            ):
                raise ValueError("Consumer or workflow revision mismatch")
            for asset in (
                "REVISION",
                "SHA256SUMS",
                "bootstrap_quality.sh",
                f"forge_ci-{version}-py3-none-any.whl",
            ):
                (root / asset).write_bytes(archive.read(asset))
            digest = verify_candidate(root, version, platform)
    except (zipfile.BadZipFile, KeyError) as exc:
        raise ValueError("Incomplete consumer evidence archive") from exc
    return {
        "artifact": matches[0]["digest"],
        "manifest": digest,
        "workflow_revision": workflow,
        "platform_version": version,
    }


def qualify(args: argparse.Namespace, policy: Record, root: Path) -> Record:
    """Reserve selected consumer jobs and confirm completed candidate receipts."""
    from forge_release.operations import monitor

    entries = inventory(policy, root)
    selected = set(args.consumer or entries)
    if not selected or selected - entries.keys() or not args.revision:
        raise ValueError("Select registered consumers and an exact platform revision")
    if policy.get("distribution") != args.repository:
        raise ValueError("Select the owning distribution profile")
    require_local(args.repository, args.revision)
    pending = list(selected)
    while pending:
        for dependency in entries[pending.pop()].get("dependencies", []):
            if dependency not in selected:
                selected.add(dependency)
                pending.append(dependency)
    edges = {name: entries[name].get("dependencies", []) for name in selected}
    sequence = order(sorted(selected), edges)[1:]
    jobs = {}
    for name in sequence:
        entry = entries[name]
        if not entry.get("enabled", True):
            raise ValueError(f"Consumer {name} is not enabled")
        branch = entry.get("branch", "main")
        repo = f"{policy['owner']}/{name}"
        sha = GitHub(repo).revision(branch)
        jobs[name] = {
            "repository": repo,
            "revision": sha,
            "branch": branch,
            "workflow": entry.get("workflow", "forge-platform.yml"),
        }
    approval(args, {"platform": args.revision, "consumers": jobs})
    outcomes: Record = {}
    for name, job in jobs.items():
        if any(outcomes[d]["state"] != "verified" for d in edges[name]):
            outcomes[name] = {"state": "blocked"}
            continue
        provider = GitHub(job["repository"])
        options = argparse.Namespace(**vars(args))
        vars(options).update(job)
        options.input = [f"platform_revision={args.revision}"]
        report = submit_workflow(provider, options, authorized_job=job)
        if report.get("run_id"):
            run_id = report["run_id"]
            result = monitor(
                provider, job["repository"], [run_id], job["revision"], args.timeout, args.json
            )
            report["state"] = result["state"]
            if report["state"] == "verified":
                gate(
                    provider,
                    run_id,
                    job["repository"],
                    job["revision"],
                    job["branch"],
                    job["workflow"],
                )
                try:
                    report.update(verify_artifact(provider, run_id, args.revision, job["revision"]))
                except (ValueError, OSError) as exc:
                    report.update(state="failed", error=str(exc))
        report.update(job, platform=args.revision, distribution=args.repository)
        record("certification", name, report)
        outcomes[name] = report
    return {
        "state": "verified"
        if all(r["state"] == "verified" for r in outcomes.values())
        else "failed",
        "consumers": outcomes,
    }


def promote(args: argparse.Namespace, policy: Record, provider: Provider) -> Record:
    """Promote a verified installed candidate only after all enrolled consumers pass."""
    from forge_release.cli import verify_candidate

    sha = checkout(Path.cwd())
    if args.repository != policy.get("distribution") or sha != args.revision:
        raise ValueError("Distribution or candidate mismatch")
    require_local(args.repository, sha)
    candidate = resolve(snapshot(), requirements({"channel": "candidate"}))
    number = candidate["version"]
    digest = verify_candidate(args.dist, number, sha)
    if candidate["digest"] != digest or candidate["revision"] != sha:
        raise ValueError("Installed candidate differs from local package")
    if provider.revision("main") != sha or provider.revision(f"v{number}") != sha:
        raise ValueError("Published release or main has moved")
    gate(provider, args.gate, args.repository, sha, "main", "package-release.yml")
    release = [r for r in provider.releases() if r["tag_name"] == f"v{number}" and not r["draft"]]
    if len(release) != 1:
        raise ValueError("Published release missing")
    verify_release(args.repository, number, manifest=digest)
    consumers = {}
    for name, entry in inventory(policy, Path.cwd()).items():
        if not entry.get("enabled", True):
            continue
        evidence = latest("certification", name)
        repo = f"{policy['owner']}/{name}"
        target = GitHub(repo)
        branch = entry.get("branch", "main")
        if (
            evidence.get("state") != "verified"
            or evidence["platform"] != sha
            or evidence["distribution"] != args.repository
            or evidence["repository"] != repo
            or not 0 <= time.time() - evidence["observed"] <= 86400
            or target.revision(branch) != evidence["revision"]
        ):
            raise ValueError(f"Stale or missing consumer evidence for {name}")
        gate(
            target,
            evidence["run_id"],
            repo,
            evidence["revision"],
            branch,
            entry.get("workflow", "forge-platform.yml"),
        )
        artifact = verify_artifact(target, evidence["run_id"], sha, evidence["revision"])
        if artifact["artifact"] != evidence["artifact"] or artifact["platform_version"] != number:
            raise ValueError(f"Consumer artifact changed for {name}")
        consumers[name] = evidence["run_id"]
    branch = policy.get("channels", {}).get("stable") if args.hosted else None
    if args.hosted and (not branch or not branch.startswith("channels/")):
        raise ValueError("Hosted promotion requires an explicit channels/ branch")
    previous = provider.revision(branch) if branch else None
    approval(
        args,
        {
            "version": number,
            "revision": sha,
            "manifest": digest,
            "consumers": consumers,
            "gate": args.gate,
            "branch": branch,
            "previous": previous,
        },
    )
    if branch and previous != sha:
        provider.integrate(branch, sha)
        if provider.revision(branch) != sha:
            raise ValueError("Hosted channel update not confirmed")

    return {"stable": activate("stable", number, expected=digest), "manifest": digest}
