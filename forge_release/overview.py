"""Read exact release qualification and publication evidence."""

import argparse
import subprocess
from pathlib import Path

from forge_core.ecosystem import Record
from forge_core.redaction import sanitize
from forge_release.console import execute
from forge_release.evidence import latest, require_local
from forge_release.operations import gate
from forge_release.provider import GitHub


def release_overview(args: argparse.Namespace) -> Record:
    """Display exact evidence, never infer publication readiness."""
    result: Record = {
        "revision": args.revision or "Unknown",
        "local validation": "UNKNOWN",
        "next action": "Inspect checkout and run local release validation",
        "hosted qualification": "UNKNOWN",
        "main integration": "UNKNOWN",
        "official packaging": "NOT VERIFIED",
        "publication": "NOT VERIFIED",
        "consumer certification": "NOT VERIFIED",
    }
    from forge_release.contracts import FILENAME
    from forge_release.discovery import diagnostics, resolve, select_profile

    root = Path.cwd()
    if (root / FILENAME).exists() or (root / FILENAME).is_symlink():
        context = resolve(root, args.profile, args.repository)
        from forge_release.terminal_state import snapshot

        host = GitHub(context.repository)
        return {**diagnostics(root, context), **snapshot(context, host, host.releases())}
    candidate = argparse.Namespace(**vars(args))
    candidate.action = "candidate"
    try:
        local = execute(candidate)
        result["version"] = local.get("version", "Unknown")
        if local.get("revision") == args.revision:
            require_local(args.repository, args.revision)
            result["local validation"] = "VERIFIED"
            result["next action"] = "Inspect required hosted qualification"
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    if not args.repository or not args.revision or not args.branch:
        return result
    _, policy = select_profile(args.repository, args.profile)
    rules = policy.get("policy", {})
    workflows = rules.get("qualification", [])
    if args.repository.casefold() != str(policy.get("distribution", "")).casefold():
        result["hosted qualification"] = "Repository differs from profile distribution"
        result["next action"] = "Verify repository identity and profile configuration"
        return result
    provider = GitHub(args.repository)
    states: Record = {}
    for workflow in workflows:
        states[workflow] = "UNKNOWN"
        try:
            rows = provider.runs(args.branch, args.revision, workflow)
            if rows:
                row = rows[0]
                if row.get("status") != "completed":
                    states[workflow] = str(row.get("status", "unknown")).upper()
                elif row.get("conclusion") != "success":
                    states[workflow] = str(row.get("conclusion", "unknown")).upper()
                else:
                    gate(provider, row["id"], args.repository, args.revision, args.branch, workflow)
                    states[workflow] = "VERIFIED"
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
    result["hosted qualification"] = states or "NO POLICY"
    target = rules.get("branch")
    if target:
        try:
            result["main integration"] = (
                "VERIFIED" if provider.revision(target) == args.revision else "NOT INTEGRATED"
            )
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
    publication = latest("publication", args.repository)
    if publication.get("revision") == args.revision and publication.get("run_id"):
        try:
            number = int(publication["run_id"])
            run = provider.run(number)
            if (
                run.get("head_sha") != args.revision
                or run.get("repository", {}).get("full_name") != args.repository
                or run.get("path") != ".github/workflows/package-release.yml"
            ):
                raise ValueError("Publication run identity mismatch")
            result["release run"] = number
            result["release status"] = run.get("conclusion") or run.get("status")
            for job in provider.jobs(number):
                name = job["name"]
                state = job.get("conclusion") or job.get("status") or "unknown"
                if name.startswith("package"):
                    result["official packaging"] = state
                elif name == "publish":
                    result["publication"] = state
                elif name == "certify":
                    result["consumer certification"] = state
                if job.get("status") == "in_progress":
                    result["active job"] = name
                    for step in job.get("steps", []):
                        if step.get("status") == "in_progress":
                            result["active step"] = step["name"]
            result["next action"] = (
                "Release complete"
                if result["consumer certification"] == "success"
                else "Inspect release run"
                if run.get("status") == "completed"
                else "Waiting for GitHub"
            )
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            result["release observation error"] = sanitize(str(exc))
    try:
        from forge_release.terminal_state import snapshot

        context = resolve(root, args.profile, args.repository)
        terminal = snapshot(context, provider, provider.releases())
        result.update(terminal)
        if terminal["completed"]:
            result["next action"] = "Release complete"
            result["main integration"] = "VERIFIED"
            result["hosted qualification"] = terminal["historical qualification"]
    except (ValueError, OSError, KeyError, subprocess.SubprocessError):
        pass
    return result
