"""Collect a bounded, sanitized GitHub Actions validation report."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from forge_ci.clipboard import copy
from forge_ci.registry import valid_repository

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
SECRET = re.compile(
    r"(?i)(github_pat_[\w]+|gh[pousr]_[\w]+|"
    r"(?:authorization|password|token|secret|api[_-]?key)\s*[:=]\s*[^\s]+)"
)
TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\S+\s+")


def sanitize(value: str) -> str:
    """Remove terminal controls and common credential patterns."""
    value = ANSI.sub("", value)
    for key, secret in os.environ.items():
        if len(secret) >= 8 and re.search(r"(?i)token|password|secret|api_key", key):
            value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"(?i)bearer\s+[^\s]+", "[REDACTED]", value)
    value = re.sub(r"https?://[^/\s@]+@", "https://[REDACTED]@", value)
    value = SECRET.sub("[REDACTED]", value)
    return "".join(c for c in value if c in "\n\t" or c.isprintable())


def gh(*args: str) -> str:
    """Read GitHub metadata using the caller's existing credentials."""
    return subprocess.check_output(["gh", *args], text=True, timeout=120)


def failed_diagnostics(raw: str) -> list[str]:
    """Extract errors and context preceding runner failure annotations."""
    lines = []
    for raw_line in raw.splitlines():
        line = sanitize(TIMESTAMP.sub("", raw_line))
        if (
            not line.strip()
            or line.startswith(("[command]", "##[group]", "##[endgroup]"))
            or re.search(r"\bPASSED\s+\[\s*\d+%\]", line)
            or re.search(r'\becho\s+["\x27].*::error::', line)
        ):
            continue
        lines.append(line)
    indices: set[int] = set()
    for index, line in enumerate(lines):
        if line.startswith("##[error]Process completed with exit code"):
            indices.update(range(max(0, index - 20), index + 1))
        elif re.search(
            r"(?i)error:|warning:|^FAILED |^E\s+|invalid-syntax|"
            r"##\[error\]|traceback|assertionerror|would reformat|Lifecycle: superseded",
            line,
        ):
            indices.add(index)
    if not indices:
        return lines[-40:] or ["No failed-step log content available"]
    return [lines[index] for index in sorted(indices)][-200:]


def collect(repo: str, run_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Collect job conclusions and failed-step log excerpts."""
    run = json.loads(
        gh(
            "run",
            "view",
            str(run_id),
            "-R",
            repo,
            "--json",
            "status,conclusion,displayTitle,url,jobs",
        )
    )
    errors: dict[str, set[str]] = {}
    ordered = sorted(
        run["jobs"],
        key=lambda item: (item["name"] in {"gate", "report"}, item["name"]),
    )
    for job in ordered:
        if job["conclusion"] not in {
            "failure",
            "timed_out",
            "cancelled",
            "action_required",
        }:
            continue
        name = sanitize(job["name"])
        if name == "summary":
            continue
        if name in {"gate", "report"} and errors:
            continue
        failed = [s["name"] for s in job.get("steps", []) if s["conclusion"] == "failure"]
        try:
            try:
                raw = gh(
                    "run",
                    "view",
                    str(run_id),
                    "-R",
                    repo,
                    "--job",
                    str(job["databaseId"]),
                    "--log-failed",
                )
                raw = "\n".join(line.split("\t", 2)[-1] for line in raw.splitlines())
            except (OSError, subprocess.SubprocessError):
                raw = gh(
                    "api",
                    f"repos/{repo}/actions/jobs/{job['databaseId']}/logs",
                    "--allow-escape-sequences",
                )
            selected = failed_diagnostics(raw)
        except (OSError, subprocess.SubprocessError):
            selected = ["Failed-job logs unavailable"]
        for line in [
            f"Failed steps: {', '.join(failed) or 'unknown'}",
            *selected[-200:],
        ]:
            if line.strip() and not line.startswith("##[error]Process completed with exit code"):
                errors.setdefault(sanitize(line)[:2000], set()).add(name)
    return run, [{"message": line, "jobs": sorted(jobs)} for line, jobs in errors.items()]


def lifecycle(run: dict[str, Any], errors: list[dict[str, Any]]) -> str:
    """Classify observed outcomes without treating unvalidated code as passing."""
    conclusion = run["conclusion"]
    if conclusion == "success":
        return "validated"
    if conclusion == "cancelled":
        return "cancelled"
    if conclusion == "timed_out" or any(job["conclusion"] == "timed_out" for job in run["jobs"]):
        return "infrastructure_timeout"
    if any(
        entry["message"].startswith("Lifecycle: superseded (")
        or entry["message"].startswith("##[notice]Lifecycle: superseded (")
        for entry in errors
    ):
        return "superseded"
    if conclusion == "failure":
        return "validation_failed"
    return "unconfirmed"


def write_report(directory: Path, run: dict[str, Any], errors: list[dict[str, Any]]) -> str:
    """Write human-readable and machine-readable reports."""
    directory.mkdir(parents=True, exist_ok=True)
    jobs = [
        {"name": sanitize(j["name"]), "conclusion": j["conclusion"]}
        for j in sorted(run["jobs"], key=lambda item: item["name"])
    ]
    summary = (
        "\n".join(
            [
                "FORGE CI VALIDATION SUMMARY",
                sanitize(run["displayTitle"]),
                f"Result: {run['conclusion'] or run['status']}",
                f"Lifecycle: {lifecycle(run, errors)}",
                sanitize(run["url"]),
                f"Unique diagnostic entries: {len(errors)}",
                "",
                *(f"{j['conclusion'] or 'pending':12} {j['name']}" for j in jobs),
            ]
        )
        + "\n"
    )
    diagnostics = "\n".join(f"[{', '.join(e['jobs'])}] {e['message']}" for e in errors) + "\n"
    if not errors:
        diagnostics = (
            "No errors detected.\n"
            if run["conclusion"] == "success"
            else "No actionable diagnostics available.\n"
        )
    (directory / "summary.txt").write_text(summary, encoding="utf-8")
    (directory / "summary.md").write_text(
        "## Forge CI validation\n\n````\n" + summary.replace("`", "'") + "````\n",
        encoding="utf-8",
    )
    (directory / "summary.json").write_text(
        json.dumps(
            {
                "title": sanitize(run["displayTitle"]),
                "status": run["status"],
                "conclusion": run["conclusion"],
                "lifecycle": lifecycle(run, errors),
                "jobs": jobs,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (directory / "errors.txt").write_text(diagnostics, encoding="utf-8")
    (directory / "errors.json").write_text(json.dumps(errors, indent=2), encoding="utf-8")
    return summary + "\n" + diagnostics


def main(arguments: list[str] | None = None) -> int:
    """Watch or retrieve a centralized validation report."""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run", type=int)
    group.add_argument("--dispatch", metavar="REPOSITORY")
    parser.add_argument("--branch")
    parser.add_argument("--target-repo", default=os.environ.get("FORGE_CI_TARGET_REPOSITORY"))
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--clipboard", action="store_true")
    parser.add_argument(
        "--concise",
        action="store_true",
        help="Print the summary and up to 20 diagnostic lines, without fetching the full log.",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(arguments)
    if not args.target_repo or not valid_repository(args.target_repo):
        parser.error("set --target-repo to a GitHub owner/repository")
    try:
        if args.dispatch:
            if not args.branch:
                parser.error("--dispatch requires --branch")
            consumer = f"{args.target_repo.split('/', 1)[0]}/{args.dispatch}"
            if not valid_repository(consumer):
                parser.error("--dispatch requires a consumer repository name")
            revision = gh(
                "api",
                f"repos/{consumer}/commits/{quote(args.branch, safe='')}",
                "--jq",
                ".sha",
            ).strip()
            response = gh(
                "api",
                "--method",
                "POST",
                f"repos/{args.target_repo}/actions/workflows/ruff-quality.yml/dispatches",
                "-f",
                "ref=main",
                "-F",
                "return_run_details=true",
                "-f",
                f"inputs[repository]={args.dispatch}",
                "-f",
                f"inputs[branch]={args.branch}",
                "-f",
                f"inputs[expected_sha]={revision}",
                "-f",
                "inputs[apply]=false",
                "-f",
                "inputs[full_gate]=true",
            )
            details = json.loads(response) if response.strip() else {}
            run_id = details.get("workflow_run_id") if isinstance(details, dict) else None
            if type(run_id) is not int or run_id <= 0:
                raise ValueError("Dispatch returned no run ID; inspect Actions before retrying.")
            args.run = run_id
            args.watch = True
            args.clipboard = True
            print(f"{args.dispatch}/{args.branch} @ {revision[:12]}")
            print(f"Workflow run: {args.run}", flush=True)
        if args.watch:
            previous = None
            while True:
                status = json.loads(
                    gh(
                        "run",
                        "view",
                        str(args.run),
                        "-R",
                        args.target_repo,
                        "--json",
                        "status,conclusion",
                    )
                )
                current = status["conclusion"] or status["status"]
                if current != previous:
                    print(f"Workflow status: {current}", flush=True)
                    previous = current
                if status["status"] == "completed":
                    break
                time.sleep(15)
        directory = args.output or Path(tempfile.mkdtemp(prefix="forge-ci-report-"))
        run = json.loads(
            gh(
                "run",
                "view",
                str(args.run),
                "-R",
                args.target_repo,
                "--json",
                "status,conclusion",
            )
        )
        if run["status"] != "completed":
            print("Workflow is still active; use --watch to wait for completion.")
            return 1
        with tempfile.TemporaryDirectory(prefix="forge-ci-download-") as staging:
            try:
                gh(
                    "run",
                    "download",
                    str(args.run),
                    "-R",
                    args.target_repo,
                    "-n",
                    "forge-ci-report",
                    "-D",
                    staging,
                )
                source = Path(staging)
                names = (
                    "summary.txt",
                    "summary.md",
                    "summary.json",
                    "errors.txt",
                    "errors.json",
                )
                files = {
                    name: sanitize((source / name).read_text(encoding="utf-8")) for name in names
                }
                directory.mkdir(parents=True, exist_ok=True)
                for name, data in files.items():
                    (directory / name).write_text(data, encoding="utf-8")
                if "Failed-job logs unavailable" in files["errors.txt"]:
                    run, errors = collect(args.target_repo, args.run)
                    report = write_report(directory, run, errors)
                else:
                    report = files["summary.txt"] + "\n" + files["errors.txt"]
            except (OSError, subprocess.SubprocessError, ValueError):
                run, errors = collect(args.target_repo, args.run)
                report = write_report(directory, run, errors)
        if run["conclusion"] != "success" and not args.concise:
            try:
                raw = gh("run", "view", str(args.run), "-R", args.target_repo, "--log")
                (directory / "runner.log").write_text(sanitize(raw), encoding="utf-8")
            except (OSError, subprocess.SubprocessError):
                print("Full runner log unavailable; see the workflow URL.")
        if args.concise:
            summary = (directory / "summary.txt").read_text(encoding="utf-8")
            diagnostics = (directory / "errors.txt").read_text(encoding="utf-8").splitlines()
            report = summary + "\n" + "\n".join(diagnostics[:20])
            if len(diagnostics) > 20:
                report += "\nSee errors.txt for the remaining diagnostics."
        print(report)
        print(f"Report directory: {directory}")
        if args.clipboard and not copy(report.encode()):
            print("Clipboard unavailable; report saved.")
        return 0 if run["conclusion"] == "success" else 1
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(sanitize(str(exc)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
