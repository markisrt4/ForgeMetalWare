"""Hosted release command handlers shared by terminal interfaces."""

import argparse
from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.ecosystem import promote, qualify
from forge_release.evidence import latest, record, require_local, reserve
from forge_release.operations import approval, gate, monitor, submit_workflow
from forge_release.provider import GitHub


def hosted(provider: GitHub, args: argparse.Namespace, policy: Record) -> Record:
    """Run the same provider and authorization checks from either interface."""
    action, repo = args.action, args.repository
    if action == "workflows":
        sha = args.revision or provider.revision(
            args.branch or provider.identity()["default_branch"]
        )
        rows = []
        for workflow in provider.workflows():
            if args.workflow and Path(workflow["path"]).name != args.workflow:
                continue
            item = {key: workflow[key] for key in ("name", "path", "state")}
            try:
                item.update(provider.definition(workflow["path"], sha))
            except (ValueError, OSError) as exc:
                item["unavailable"] = str(exc)
            rows.append(item)
        return {"revision": sha, "workflows": rows}
    if action == "releases":
        return {
            "releases": [
                {k: r.get(k) for k in ("tag_name", "draft", "published_at", "html_url")}
                for r in provider.releases()
            ]
        }
    if action == "status":
        rows = (
            [provider.run(n) for n in args.run]
            if args.run
            else provider.runs(args.branch, args.revision, args.workflow)
        )
        if args.run:
            rows = [
                r
                for r in rows
                if (not args.revision or args.revision == r["head_sha"])
                and (not args.branch or args.branch == r["head_branch"])
                and (not args.workflow or Path(r["path"]).name == args.workflow)
            ]
        return {
            "runs": [
                {
                    k: run.get(k)
                    for k in (
                        "id",
                        "name",
                        "path",
                        "status",
                        "conclusion",
                        "head_branch",
                        "head_sha",
                        "run_started_at",
                        "updated_at",
                        "html_url",
                    )
                }
                for run in rows
            ]
        }
    if action == "resume-certification":
        from forge_release.certification_recovery import resume_certification

        return resume_certification(provider, args, policy)
    if action == "dispatch":
        if args.workflow in {"resume-release.yml"}:
            raise ValueError("Use the dedicated release recovery path")
        return submit_workflow(provider, args)
    if action in {"resume", "watch"}:
        if action == "resume":
            saved = latest("watch", repo)
            if not saved:
                raise ValueError("No watch session for this repository")
            args.run, args.revision = saved["runs"], saved["revision"]
            if saved.get("original_run"):
                return monitor(
                    provider,
                    repo,
                    args.run,
                    args.revision,
                    args.timeout,
                    args.json,
                    original_run=saved["original_run"],
                )
        return monitor(provider, repo, args.run, args.revision, args.timeout, args.json)
    if action == "certify":
        return qualify(args, policy, Path.cwd())
    if action == "promote":
        if not args.gate:
            raise ValueError("Supply the package --gate")
        return promote(args, policy, provider)
    if action == "stage":
        branch = policy.get("channels", {}).get("candidate")
        if (
            repo != policy.get("distribution")
            or not branch
            or not branch.startswith("channels/")
            or branch == policy.get("channels", {}).get("stable")
        ):
            raise ValueError("Select a distinct candidate channel in the distribution profile")
        require_local(repo, args.revision)
        previous = provider.revision(branch)
        approval(args, {"branch": branch, "previous": previous, "revision": args.revision})
        if previous != args.revision:
            provider.integrate(branch, args.revision)
        if provider.revision(branch) != args.revision:
            raise ValueError("Hosted candidate update not confirmed")
        return {"channel": branch, "revision": args.revision}
    if action in {"qualification", "integrate"}:
        sha = args.revision
        if not args.branch or not sha:
            raise ValueError("Supply --branch and --revision")
        if action == "qualification" and (not args.gate or not args.workflow):
            raise ValueError("Supply --gate and --workflow")
        local = require_local(repo, sha)
        if action == "qualification":
            run = gate(provider, args.gate, repo, sha, args.branch, args.workflow)
            gates = {args.workflow: run["id"]}
        else:
            rules = policy.get("policy", {})
            required = rules.get("qualification", [])
            if (
                policy.get("distribution") != repo
                or not required
                or len(set(required)) != len(required)
            ):
                raise ValueError("Integration requires an explicit matching qualification policy")
            numbers = args.run
            if len(required) == 1 and args.gate and args.workflow == required[0] and not numbers:
                numbers = [args.gate]
            elif args.gate or args.workflow:
                raise ValueError("Use --run for multiple qualification workflows")
            if len(numbers) != len(required) or len(set(numbers)) != len(required):
                raise ValueError("Supply one distinct --run per required workflow, in policy order")
            gates = {
                workflow: gate(provider, number, repo, sha, args.branch, workflow)["id"]
                for workflow, number in zip(required, numbers, strict=True)
            }
        if provider.revision(args.branch) != sha:
            raise ValueError("Source branch moved")
        result: Record = {"local": local, "gates": gates, "revision": sha}
        if action == "integrate":
            from forge_release.discovery import BUILTIN, resolve
            from forge_release.preflight import preflight, revalidate

            context = resolve(Path.cwd(), args.profile, repo)
            if context.contract_source != BUILTIN:
                raise ValueError("Independent integration is unavailable")
            plan = preflight(provider, policy, args.branch, sha, context=context)
            target, before = plan["target"], plan["target_revision"]
            approval(args, dict(plan, operation=action, evidence=result))
            require_local(repo, sha)
            for workflow, number in gates.items():
                gate(provider, number, repo, sha, args.branch, workflow)
            revalidate(provider, context, plan)
            if before != sha:
                provider.integrate(target, sha)
            if provider.revision(target) != sha:
                raise ValueError("Integration not confirmed")
            result["integrated"] = target
        return result
    if len(args.run) != 1 or args.run[0] < 1:
        raise ValueError("Supply one positive --run")
    number = args.run[0]
    if action == "jobs":
        return {
            "jobs": [
                {
                    k: j.get(k)
                    for k in (
                        "id",
                        "name",
                        "status",
                        "conclusion",
                        "steps",
                        "started_at",
                        "completed_at",
                    )
                }
                for j in provider.jobs(number)
            ]
        }
    if action == "logs":
        return {"logs": provider.logs(number)}
    if action == "artifacts":
        return {"artifacts": provider.artifacts(number)}
    if action in {"cancel", "rerun"}:
        run = provider.run(number)
        if action == "rerun" and (
            run["conclusion"] != "failure"
            or str(run.get("display_title", "")).startswith(
                ("Forge publication / ", "Forge certification / ")
            )
            or run["path"].endswith(("package-release.yml", "resume-release.yml"))
        ):
            raise ValueError("Only failed non-publication runs can be retried")
        operation = {"run": number, "attempt": run["run_attempt"], "revision": run["head_sha"]}
        token = approval(args, operation)
        reserve(token)
        record("operation", token, dict(operation, state="pending"))
        provider.control(number, action)
        return dict(operation, state="requested")
    raise ValueError("Unknown hosted action")
