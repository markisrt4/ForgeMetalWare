"""Shared noninteractive and dashboard release command handlers."""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

from forge_core.clipboard import copy
from forge_core.ecosystem import Record
from forge_core.platform import snapshot
from forge_core.redaction import sanitize
from forge_release.ecosystem import overview, promote, qualify
from forge_release.evidence import (
    checkout,
    latest,
    record,
    require_local,
    reserve,
    tooling,
    validate,
)
from forge_release.operations import approval, gate, monitor, submit_workflow
from forge_release.provider import GitHub

ACTIONS = (
    "dashboard",
    "advanced-dashboard",
    "status",
    "workflows",
    "jobs",
    "watch",
    "logs",
    "artifacts",
    "dispatch",
    "resume",
    "resume-certification",
    "cancel",
    "rerun",
    "ecosystem",
    "versions",
    "releases",
    "candidate",
    "contract",
    "configure-profile",
    "preflight",
    "retire",
    "publish-only",
    "observe-publication",
    "prepare-release",
    "prepare-candidate",
    "release",
    "validate",
    "qualification",
    "integrate",
    "stage",
    "package",
    "certify",
    "promote",
    "session",
)


def options(arguments: list[str]) -> argparse.Namespace:
    """Parse management operations without changing legacy release arguments."""
    descriptions = {
        "publish-only": "Approve publication of an already integrated, fully qualified independent product.",
        "observe-publication": "Verify an existing receipt using --repository and --version without dispatch.",
        "contract": "Inspect the local release contract and profile without contacting GitHub.",
        "prepare-candidate": (
            "Plan local version preparation with --bump or --version; "
            "apply only with the returned --approve token."
        ),
        "candidate": (
            "Inspect the local candidate version and revision. Verify artifacts in --dist "
            "when present; does not package or publish."
        ),
        "preflight": (
            "Inspect release readiness and qualification policy. Select --repository "
            "or --profile; --branch and --revision identify the source checkout."
        ),
        "prepare-release": (
            "Run qualification and integration using the existing candidate version. "
            "Select --repository or --profile and the source --branch and --revision. "
            "Use --approve only with the token returned by the release engine."
        ),
    }
    action = next((item for item in arguments if item in ACTIONS), "")
    parser = argparse.ArgumentParser(
        prog="forge-release",
        description=descriptions.get(action),
    )
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("--repository", "--repo", default="")
    parser.add_argument("--branch", default="")
    parser.add_argument("--candidate-branch", help="Eligible destination for prepare-candidate")
    parser.add_argument("--revision", default="")
    parser.add_argument("--workflow", default="", help="Workflow filename")
    parser.add_argument("--run", type=int, action="append", default=[])
    parser.add_argument("--retry-run", type=int, help="Failed certification recovery run")
    parser.add_argument("--gate", type=int)
    long_watch = action in {
        "dashboard",
        "release",
        "prepare-release",
        "resume-certification",
        "resume",
    }
    parser.add_argument("--timeout", type=int, default=86400 if long_watch else 900)
    parser.add_argument("--input", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--consumer", action="append", default=[])
    parser.add_argument("--approve")
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--profile")
    parser.add_argument("--distribution", default="", help="Distribution for configure-profile")
    parser.add_argument("--bump", choices=("patch", "minor", "major"))
    parser.add_argument("--version")
    parser.add_argument("--hosted", action="store_true")
    parser.add_argument(
        "--force", action="store_true", help="Always rerun local release validation"
    )
    workers = parser.add_mutually_exclusive_group()
    workers.add_argument("--workers", help="Worker allocation for local qualification")
    workers.add_argument("--serial", dest="workers", action="store_const", const="1")
    transfer = parser.add_mutually_exclusive_group()
    transfer.add_argument("--export-evidence", type=Path)
    transfer.add_argument("--import-evidence", type=Path)
    parser.add_argument(
        "--evidence-key",
        type=Path,
        help="Private shared key file for authenticated validation transfer",
    )
    cleanup = parser.add_mutually_exclusive_group()
    cleanup.add_argument("--apply", action="store_true")
    cleanup.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--clipboard", action="store_true")
    args = parser.parse_args(arguments)
    if (args.apply or args.dry_run) and args.action != "retire":
        parser.error("Cleanup options require retire")
    if args.retry_run is not None and args.action != "resume-certification":
        parser.error("--retry-run requires resume-certification")
    if (
        args.force or args.export_evidence or args.import_evidence or args.evidence_key
    ) and args.action != "validate":
        parser.error("Evidence controls require validate")
    if bool(args.export_evidence or args.import_evidence) != bool(args.evidence_key) or (
        args.force and args.import_evidence
    ):
        parser.error("Transfer requires --evidence-key and imports cannot be forced")
    if args.workers is not None and (
        args.action not in {"validate", "prepare-release", "release"} or args.import_evidence
    ):
        parser.error("Worker selection requires local release qualification")
    return args


def candidate(args: argparse.Namespace) -> Record:
    """Inspect or create a candidate with the existing release packaging gate."""
    from forge_release.cli import verify_candidate

    root = Path.cwd()
    sha = checkout(root)
    number = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    if args.revision and args.revision != sha:
        raise ValueError("Candidate is not the requested source revision")
    if args.action == "package":
        require_local(args.repository, sha)
        approval(args, {"revision": sha, "version": number, "output": str(args.dist.absolute())})
        from forge_core.platform import project_environment

        runtime = Path(os.environ.get("FORGE_RUNTIME", sys.prefix))
        tools = project_environment(root, runtime) / "bin"
        env = dict(os.environ, PATH=os.pathsep.join((str(tools), os.environ["PATH"])))
        subprocess.run(
            ["bash", "development/package_candidate.sh", str(args.dist.absolute())],
            check=True,
            cwd=root,
            stdout=sys.stderr,
            env=env,
        )
        if checkout(root) != sha:
            raise ValueError("Source changed during packaging")
    result: Record = {"revision": sha, "version": number, "tooling": tooling(), "state": "unknown"}
    if args.dist.exists() or args.action == "package":
        result.update(manifest=verify_candidate(args.dist, number, sha), state="verified")
    return result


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


def execute(args: argparse.Namespace) -> Record:
    """Discover product policy only for release planning and execution."""
    from forge_release.contracts import FILENAME

    if args.action == "configure-profile":
        from forge_release.profile_setup import configure

        return configure(args, Path.cwd())
    if args.action == "retire":
        from forge_release.discovery import resolve
        from forge_release.retirement import retire

        candidate_context = resolve(Path.cwd(), args.profile, args.repository)
        args.repository = candidate_context.repository
        return retire(GitHub(args.repository), candidate_context, args)
    if args.action == "publish-only":
        from forge_release.product_publication import publish_product

        return publish_product(args)
    if args.action == "observe-publication":
        from forge_release.product_publication import observe_product

        if not args.repository or not args.version:
            raise ValueError("Supply --repository and --version for the original publication")
        return observe_product(GitHub(args.repository), args.version, args.timeout, args.json)
    local = Path.cwd() / FILENAME
    has_contract = local.exists() or local.is_symlink()
    if has_contract and args.action == "dispatch":
        from forge_release.discovery import resolve

        product = resolve(Path.cwd(), args.profile)
        if (
            not args.repository or args.repository == product.repository
        ) and args.workflow == product.contract["publication"]["workflow"]:
            raise ValueError("Use publish-only for the declared publication workflow")
    if has_contract and args.action == "package":
        raise ValueError(
            "Independent packaging operations are unavailable. Use forge-release contract."
        )
    if args.action == "prepare-candidate":
        from forge_release.candidate_prepare import prepare_candidate

        return prepare_candidate(args, Path.cwd())
    from forge_release.discovery import command_policy

    context, policy = command_policy(args, Path.cwd(), has_contract)
    if context is not None and args.action == "contract":
        from forge_release.discovery import diagnostics

        return diagnostics(Path.cwd(), context)
    if context is not None and args.action == "candidate":
        if checkout(Path.cwd()) != context.revision:
            raise ValueError("Candidate checkout changed")
        return dict(context.describe(), state="unknown", tooling=tooling())
    if args.revision and not re.fullmatch("[0-9a-f]{40}", args.revision):
        raise ValueError("Expected a full lowercase commit SHA")
    if args.action == "versions":
        return snapshot()
    if args.action == "ecosystem":
        return overview(policy, Path.cwd(), args.hosted)
    if args.action in {"candidate", "package"}:
        return candidate(args)
    if args.action == "session":
        return {
            key: latest(key, args.repository) for key in ("watch", "dispatch", "monitor", "failure")
        }
    if not args.repository:
        raise ValueError("Specify --repository owner/name or select a hosted --profile")
    provider = GitHub(args.repository)
    if context is not None:
        from forge_release.preflight import preflight

        if checkout(Path.cwd()) != args.revision:
            raise ValueError("Checkout differs from requested release revision")
        if args.action in {"prepare-release", "release"}:
            from forge_release.orchestrate import qualify_and_integrate

            from forge_release.retirement import automatic_cleanup

            return automatic_cleanup(
                provider,
                context,
                args,
                qualify_and_integrate(provider, args, policy, context=context),
            )
        result = preflight(provider, policy, args.branch, args.revision, context=context)
        from forge_release.qualification import qualification_plan

        result["required_workflows"] = result["qualification"]
        result["qualification"] = qualification_plan(
            provider, policy, args.repository, args.branch, args.revision, context=context
        )
        return result
    if args.action == "validate":
        from forge_release.evidence import transfer

        if args.import_evidence:
            transfer(
                Path.cwd(), args.repository, args.import_evidence, args.evidence_key, receive=True
            )
            return {"state": "verified", "source": "import"}
        status = validate(Path.cwd(), args.repository, force=args.force, workers=args.workers)
        if not status and args.export_evidence:
            transfer(
                Path.cwd(), args.repository, args.export_evidence, args.evidence_key, receive=False
            )
        return {"state": "failed" if status else "verified", "tooling": tooling()}
    return hosted(provider, args, policy)


def console(arguments: list[str]) -> int:
    """Emit sanitized reports and preserve operational failures across restarts."""
    args = options(arguments or ["dashboard"])
    try:
        if args.action in {
            "dashboard",
            "advanced-dashboard",
            "release",
            "prepare-release",
            "prepare-candidate",
            "preflight",
            "contract",
            "retire",
            "publish-only",
        }:
            from forge_release.profile_setup import choose

            choose(args, Path.cwd())
        if args.action == "dashboard":
            from forge_release.simple_ui import simple_dashboard

            return simple_dashboard(args)
        if args.action == "advanced-dashboard":
            from forge_release.dashboard import dashboard

            return dashboard(args)
        from forge_core.terminal import enabled
        from forge_release.operations import ApprovalRequired

        try:
            result = execute(args)
        except ApprovalRequired as challenge:
            if (
                not challenge.plan
                or not challenge.token
                or args.approve is not None
                or args.json
                or not sys.stdin.isatty()
                or not enabled()
            ):
                raise
            print(sanitize(challenge.plan))
            if input("Approve this exact plan [y/N]? ").strip().lower() != "y":
                print("Cancelled before submission.")
                return 1
            args.approve = challenge.token
            result = execute(args)
        output = json.dumps(result, indent=None if args.json else 2)
        if not args.json and "logs" in result:
            output = result["logs"]
        if (
            args.action in {"release", "prepare-release", "resume-certification"}
            and not args.json
            and enabled()
        ):
            from rich.console import Console

            from forge_release.simple_ui import show_result

            show_result(Console(), result)
        else:
            print(output)
        if args.clipboard:
            copy(output.encode())
        state = result.get("state")
        return (
            {"failed": 1, "pending": 2, "unknown": 2, "conflict": 2}.get(state, 0)
            if isinstance(state, str)
            else 0
        )
    except KeyboardInterrupt:
        return 130
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        message = sanitize(str(exc))
        if args.repository and args.action not in {"contract", "preflight"}:
            record("failure", args.repository, {"action": args.action, "error": message})
        if args.json:
            print(json.dumps({"state": "failed", "error": message}))
        else:
            print(f"Release stopped: {message}", file=sys.stderr)
        return 2
