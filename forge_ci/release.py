"""Plan and authorize one immutable ForgeMetalWare package workflow."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tomllib
from contextlib import closing
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Any

from forge_ci.onboarding_release import verify_checksums
from forge_ci.registry import release_targets, valid_repository
from forge_ci.release_pins import verify_pins
from forge_core.persistence import ExecutionKey
from forge_core.sqlite_store import SQLiteExecutionStore
from forge_core.submission import SubmissionState, submit


def version_tuple(value: str) -> tuple[int, ...]:
    """Accept stable semantic versions supported by the publication workflow."""
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", value):
        raise ValueError("Expected a stable major.minor.patch version")
    return tuple(map(int, value.split(".")))


def order(names: list[str], edges: dict[str, list[str]]) -> list[str]:
    """Require a closed, acyclic release graph rooted at the engine."""
    if set(edges) - set(names) or "forge-ci" in names:
        raise ValueError("Unknown release consumer")
    graph: TopologicalSorter[str] = TopologicalSorter()
    graph.add("forge-ci")
    for name in sorted(names):
        deps = edges.get(name, [])
        if not isinstance(deps, list) or not all(
            isinstance(dep, str) and dep in names for dep in deps
        ):
            raise ValueError("Unknown dependency")
        graph.add(name, "forge-ci", *sorted(deps))
    return list(graph.static_order())


def verify_candidate(directory: Path, version: str, sha: str) -> str:
    """Verify package_candidate.sh outputs and bind approval to their manifest."""
    version_tuple(version)
    files = [
        "REVISION",
        "SHA256SUMS",
        "bootstrap_quality.sh",
        f"forge_ci-{version}-py3-none-any.whl",
    ]
    if any(
        not (directory / name).is_file() or (directory / name).is_symlink()
        for name in files
    ):
        raise ValueError("Missing or unsafe package candidate")
    if (directory / "REVISION").read_text().strip() != sha:
        raise ValueError("Candidate revision mismatch")
    verify_checksums(directory, version)
    manifest = (directory / "SHA256SUMS").read_bytes()
    if len(manifest.splitlines()) != 2:
        raise ValueError("Unexpected release assets")
    return hashlib.sha256(manifest).hexdigest()


def github(endpoint: str, data: dict[str, object] | None = None) -> Any:
    """Use authenticated gh without echoing API response bodies on failure."""
    command = ["gh", "api", "--hostname", "github.com", endpoint]
    if data is not None:
        command.extend(["--method", "POST", "--input", "-"])
    response = subprocess.run(
        command,
        input=json.dumps(data).encode() if data else None,
        capture_output=True,
        timeout=45,
        check=False,
    )
    if response.returncode:
        raise OSError("GitHub request failed")
    return json.loads(response.stdout or b"{}")


def release(args: argparse.Namespace) -> int:
    """Separate local planning, read-only verification, dispatch and recovery."""
    root = Path.cwd()
    repo = args.repository
    if not valid_repository(repo) or not repo.endswith("/forge-ci"):
        raise ValueError("Expected owner/forge-ci")
    targets = release_targets(root / "repositories.toml", repo.split("/")[0])
    if not targets:
        raise ValueError("Empty release enrollment")
    edges = (
        tomllib.loads(args.graph.read_text()).get("dependencies", {})
        if args.graph
        else {}
    )
    if not isinstance(edges, dict):
        raise ValueError("Invalid graph")
    names = order([name for name, _, _ in targets], edges)
    version = args.version
    version_tuple(version)
    tag = "v" + version
    plan: dict[str, object] = {
        "repository": repo,
        "tag": tag,
        "order": names,
        "targets": targets,
    }
    if args.action == "plan":
        print(json.dumps(plan))
        return 0
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    endpoint = f"repos/{repo}"
    remote = github(endpoint)
    if (
        remote["full_name"] != repo
        or type(remote["id"]) is not int
        or remote["id"] <= 0
    ):
        raise ValueError("Repository mismatch")
    workflow = endpoint + "/actions/workflows/package-release.yml"
    key = ExecutionKey(
        "release", int(remote["owner"]["id"]), remote["id"], tag, "package"
    )
    state = (
        Path(
            subprocess.check_output(
                ["git", "rev-parse", "--absolute-git-dir"], text=True
            ).strip()
        )
        / "forge-release.sqlite3"
    )
    digest = ""
    if args.action != "recover":
        if version_tuple(version) <= version_tuple("0.10.4"):
            raise ValueError("Protected release")
        if subprocess.check_output(["git", "status", "--porcelain"]):
            raise ValueError("Clean checkout required")
        if (
            tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
            != version
            or github(endpoint + "/commits/main")["sha"] != sha
        ):
            raise ValueError("Version or main revision mismatch")
        if github(endpoint + "/git/matching-refs/tags/" + tag):
            raise ValueError("Existing or overlapping tag")
        digest = verify_candidate(args.dist, version, sha)
        plan["consumer_revisions"] = verify_pins(
            repo.split("/")[0], targets, version, github
        )
        gate = github(endpoint + f"/actions/runs/{args.gate}")
        if not (
            gate["head_sha"] == sha
            and gate["head_branch"] == "main"
            and gate["conclusion"] == "success"
            and gate["event"] == "workflow_dispatch"
            and gate["path"] == ".github/workflows/package-release.yml"
            and gate["head_repository"]["id"] == remote["id"]
        ):
            raise ValueError("A successful package gate on this revision is required")
        approval = f"{repo}@{sha}:{tag}:{digest}"
        plan.update(approval=approval, gate=args.gate)
        if args.action == "verify" or args.dry_run:
            print(json.dumps(plan))
            return 0
        if args.approve != approval:
            raise ValueError("Exact publication approval required")

    def dispatch(correlation: str) -> int:
        """Start only the guarded, main-only publication workflow."""
        response = github(
            workflow + "/dispatches",
            {
                "ref": "main",
                "return_run_details": True,
                "inputs": {
                    "publish": True,
                    "request_id": correlation,
                    "expected_sha": sha,
                    "manifest_sha256": digest,
                },
            },
        )
        return int(response["workflow_run_id"])

    def find(correlation: str) -> list[int]:
        """Reconcile an ambiguous submission without creating another one."""
        runs = github(
            workflow + "/runs?event=workflow_dispatch&branch=main&per_page=100"
        )
        return [
            r["id"]
            for r in runs["workflow_runs"]
            if r["display_title"] == f"Forge release / {correlation}"
            and r["head_repository"]["id"] == remote["id"]
        ]

    if state.is_symlink() or (args.action == "recover" and not state.is_file()):
        raise ValueError("Unsafe release store")
    with closing(sqlite3.connect(state, timeout=10)) as db:
        os.chmod(state, 0o600)
        store = SQLiteExecutionStore(db)
        if args.action == "recover":
            row = db.execute(
                "SELECT request_id FROM forge_executions_v1 WHERE capability=? AND installation_id=? AND repository_id=? AND sha=? AND scope=? AND base_sha=''",
                (
                    key.capability,
                    key.installation_id,
                    key.repository_id,
                    key.sha,
                    key.scope,
                ),
            ).fetchone()
            if row is None:
                raise ValueError("No release reservation")
        result = submit(
            store, key, dispatch if args.action == "publish" else lambda _: 0, find
        )
        print(
            json.dumps(
                {
                    "submission": result.state.value,
                    "request": result.correlation,
                    "run_id": result.run_id,
                    "tag": tag,
                }
            )
        )
        return 0 if result.state is SubmissionState.CONFIRMED else 2


def main() -> int:
    """Parse explicit release operations. Planning never calls GitHub."""
    parser = argparse.ArgumentParser(prog="forge-release")
    parser.add_argument("action", choices=("plan", "verify", "publish", "recover"))
    parser.add_argument("version")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--dist", type=Path, default=Path("dist"))
    parser.add_argument("--graph", type=Path)
    parser.add_argument("--gate", type=int)
    parser.add_argument("--approve")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.action in ("verify", "publish") and (not args.gate or args.gate < 1):
        parser.error("A positive --gate run ID is required")
    try:
        return release(args)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        print(f"Release stopped: {exc}", file=sys.stderr)
        return 2
