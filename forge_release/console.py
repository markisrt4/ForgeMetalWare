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
from forge_core.diagnostics import outcome_detail
from forge_core.ecosystem import Record
from forge_core.lifecycle import release_outcome
from forge_core.platform import snapshot
from forge_core.redaction import sanitize
from forge_release.ecosystem import overview
from forge_release.evidence import (
    checkout,
    latest,
    record,
    require_local,
    tooling,
    validate,
)
from forge_release.hosted_console import hosted as hosted  # noqa: PLC0414
from forge_release.hosted_readiness import PrerequisiteError
from forge_release.operations import ApprovalRequired, approval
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
        "release": (
            "Start or resume one release with --version VERSION from the clean candidate "
            "checkout. Review each operation interactively or supply the exact --approve "
            "token for noninteractive use."
        ),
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
    parser.add_argument(
        "--retry-run", type=int, help="Failed certification recovery or independent publication run"
    )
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
    if action == "release":
        parser.add_argument(
            "--yes",
            "-y",
            action="store_true",
            help="Confirm the initial routine release plan only. Changes require exact approval.",
        )
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--profile")
    parser.add_argument("--distribution", default="", help="Distribution for configure-profile")
    parser.add_argument("--bump", choices=("patch", "minor", "major"))
    parser.add_argument("--version")
    parser.add_argument("--materialize", type=Path, help="Save verified assets to a new directory")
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
    if getattr(args, "yes", False) and (args.action != "release" or args.approve is not None):
        parser.error("--yes requires release and cannot be combined with --approve")
    if args.materialize is not None and args.action != "observe-publication":
        parser.error("--materialize requires observe-publication")
    if (args.apply or args.dry_run) and args.action != "retire":
        parser.error("Cleanup options require retire")
    if args.retry_run is not None and args.action not in {"resume-certification", "publish-only"}:
        parser.error("--retry-run requires resume-certification or publish-only")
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


def execute(args: argparse.Namespace) -> Record:
    """Discover product policy only for release planning and execution."""
    if args.action in {"prepare-release", "prepare-candidate"}:
        from forge_core.repository_lock import repository_writer

        with repository_writer(Path.cwd()) as acquired:
            if not acquired:
                raise ValueError("Release preparation deferred while repository is busy")
            return _execute(args)
    return _execute(args)


def _execute(args: argparse.Namespace) -> Record:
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
        return observe_product(
            GitHub(args.repository),
            args.version,
            args.timeout,
            args.json,
            destination=args.materialize,
        )
    local = Path.cwd() / FILENAME
    has_contract = local.exists() or local.is_symlink()
    if args.action == "resume-certification":
        from forge_release.profile_setup import certification_profile

        certification_profile(args, Path.cwd(), local=has_contract)
    if has_contract and args.action == "resume-certification":
        from forge_release.discovery import resolve
        from forge_release.product_certification import resume_product

        product = resolve(Path.cwd(), args.profile, args.repository)
        if (
            args.version != product.version
            or len(args.run) != 1
            or args.run[0] <= 0
            or args.retry_run is not None
            or args.workflow
            or args.input
            or args.branch
            or args.revision
        ):
            raise ValueError(
                "Product recovery requires only the exact --version and original --run"
            )
        args.repository = product.repository
        if checkout(Path.cwd()) != product.revision:
            raise ValueError("Checkout differs from requested release revision")
        resumed = resume_product(GitHub(product.repository), args, product)
        if resumed is None:
            raise ValueError("No existing publication to resume")
        return resumed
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
            "prepare-release",
            "prepare-candidate",
            "preflight",
            "contract",
            "retire",
            "publish-only",
        }:
            from forge_release.profile_setup import choose

            if args.action in {"dashboard", "advanced-dashboard"}:
                from forge_release.profile_setup import dashboard_profile

                if not dashboard_profile(args, Path.cwd()):
                    return 0
            else:
                choose(args, Path.cwd())
        if args.action == "dashboard":
            from forge_release.simple_ui import simple_dashboard

            return simple_dashboard(args)
        if args.action == "advanced-dashboard":
            from forge_release.dashboard import dashboard

            return dashboard(args)
        from forge_core.terminal import enabled

        try:
            if args.action == "release":
                from forge_release.session import run_session

                completed = run_session(args, execute, input)
                if completed is None:
                    return 1
                result = completed
            else:
                result = execute(args)
        except ApprovalRequired as challenge:
            if (
                args.action == "release"
                or not challenge.plan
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
        outcome = release_outcome(result.get("state"))
        if outcome.status and not args.json and sys.stderr.isatty():
            print(outcome_detail(outcome), file=sys.stderr)
        return outcome.status
    except KeyboardInterrupt:
        if args.action == "release" and args.json:
            print(
                json.dumps(
                    {"state": "interrupted", "session": getattr(args, "release_progress", {})}
                )
            )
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
            failure: Record = {"state": "failed", "error": message}
            if args.action == "release" and hasattr(args, "release_progress"):
                failure["session"] = args.release_progress
            if isinstance(exc, ApprovalRequired) and exc.token:
                failure["approval_required"] = True
                failure["approval_token"] = exc.token
            if isinstance(exc, PrerequisiteError):
                failure["prerequisite"] = exc.finding
            print(json.dumps(failure))
        else:
            print(f"Release stopped: {message}", file=sys.stderr)
        return 2
