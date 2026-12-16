"""Preflight isolated audit inputs before an explicitly requested private scan."""

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from forge_audit.policy import safe_path
from forge_audit.profiles import repository_policy
from forge_audit.registry import repository_paths


def snapshot(
    registry: Path, checkouts: Path, profiles: Path, config: Path
) -> dict[str, object]:
    """Bind audit evidence to clean, complete local clones and trusted policy inputs."""
    paths = repository_paths(registry, checkouts)
    evidence: dict[str, object] = {
        "registry": hashlib.sha256(registry.read_bytes()).hexdigest(),
        "gitleaks": hashlib.sha256(config.read_bytes()).hexdigest(),
    }
    for path in paths:
        repository_policy(profiles, path)

        def git(*args: str, checkout: Path = path) -> bytes:
            """Only read local Git metadata without printing paths or diagnostics."""
            return subprocess.run(
                ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", *args],
                cwd=checkout,
                capture_output=True,
                check=True,
                timeout=120,
            ).stdout.strip()

        origin = git("remote", "get-url", "origin").decode().removesuffix(".git")
        if (
            origin.rsplit("/", 1)[-1].casefold() != path.name.casefold()
            or git("rev-parse", "--show-toplevel") != os.fsencode(path)
            or git("rev-parse", "--is-shallow-repository") != b"false"
            or git("status", "--porcelain", "--untracked-files=all")
            or git("for-each-ref", "--format=%(objectname)", "refs/replace")
            or not git("for-each-ref", "--format=%(objectname)", "refs/remotes")
        ):
            raise ValueError("Incomplete checkout")
        evidence[path.name] = {
            "head": git("rev-parse", "HEAD").decode("ascii"),
            "refs": hashlib.sha256(git("show-ref")).hexdigest(),
            "profile": hashlib.sha256(
                (profiles / (path.name + ".toml")).read_bytes()
            ).hexdigest(),
        }
    return evidence


def verify_report(data: object, code: int, inputs: dict[str, object]) -> None:
    """Require a matching status and ordered evidence for every enrolled checkout."""
    identities = tuple(os.environ.get("FORGE_AUDIT_IDENTITIES", "").splitlines())
    expected = [
        safe_path(name, identities)
        for name in inputs
        if name not in {"registry", "gitleaks"}
    ]
    if (
        not isinstance(data, dict)
        or data.get("status") != code
        or code not in (0, 1, 2)
    ):
        raise ValueError("Unexpected scan status")
    rows = data.get("repositories")
    if not isinstance(rows, list) or not expected or len(rows) != len(expected):
        raise ValueError("Missing repository evidence")
    for name, row in zip(expected, rows, strict=True):
        if (
            not isinstance(row, dict)
            or row.get("repository") != name
            or row.get("status") not in (0, 1, 2)
        ):
            raise ValueError("Unrecognized repository evidence")
        summary = row.get("summary")
        if (
            not isinstance(summary, dict)
            or not isinstance(row.get("results"), list)
            or summary.get("findings") != len(row["results"])
        ):
            raise ValueError("Invalid scan summary")
        if row["status"] != 2 and (
            summary.get("skipped") != 0
            or summary.get("gitleaks_status") not in (0, 1)
            or summary["gitleaks_status"] > row["status"]
        ):
            raise ValueError("Missing coverage")
    if max(row["status"] for row in rows) != code:
        raise ValueError("Inconsistent outcome")


def run(args: argparse.Namespace) -> int:
    """Keep every report in a unique private directory outside scanned trees."""
    root = Path(__file__).resolve().parents[1]
    registry = (
        getattr(args, "registry", None) or root / "audit-repositories.toml"
    ).resolve(strict=True)
    checkouts, profiles, output, config = (
        p.resolve(strict=True)
        for p in (args.checkouts, args.profiles, args.output, args.gitleaks)
    )
    for directory in (output, profiles):
        info = directory.stat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("Expected owner-only directories")
    if (
        any(
            path.is_relative_to(base)
            for path in (output, profiles, config)
            for base in (checkouts, root)
        )
        or not config.is_file()
        or not shutil.which("gitleaks")
        or (
            not getattr(args, "generic_only", False)
            and not os.environ.get("FORGE_AUDIT_IDENTITIES", "").strip()
        )
    ):
        raise ValueError("Missing private inputs")
    before = snapshot(registry, checkouts, profiles, config)
    if not args.execute:
        print("Private audit preflight passed. No scans executed.")
        return 0
    destination = Path(tempfile.mkdtemp(prefix="certification-", dir=output))
    command = [
        sys.executable,
        "-I",
        "-m",
        "forge_audit.cli",
        "scan",
        "--all-repositories",
        str(registry),
        "--checkout-root",
        str(checkouts),
        "--profile-dir",
        str(profiles),
        "--gitleaks-config",
        str(config),
        "--format",
        "json",
    ]
    result = 0
    evidence: dict[str, object] = {"inputs": before}
    for scope, flags in (
        ("current", ["--full"]),
        ("history", ["--history", "--commit-metadata"]),
    ):
        path = destination / (scope + ".json")
        with path.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            code = subprocess.run(
                [*command, *flags],
                stdout=stream,
                stderr=subprocess.DEVNULL,
                check=False,
            ).returncode
            stream.flush()
            os.fsync(stream.fileno())
        verify_report(json.loads(path.read_bytes()), code, before)
        if snapshot(registry, checkouts, profiles, config) != before:
            raise ValueError("Invalid scan evidence")
        result = max(result, code)
        with path.open("rb") as report:
            evidence[scope] = {
                "exit": code,
                "sha256": hashlib.file_digest(report, "sha256").hexdigest(),
            }
    with (destination / "manifest.json").open("x", encoding="utf-8") as manifest:
        os.fchmod(manifest.fileno(), 0o600)
        json.dump(evidence, manifest)
        manifest.flush()
        os.fsync(manifest.fileno())
    print(
        "Private audit finished. Review both reports in the protected output directory."
    )
    return result


def main() -> int:
    """Default to preflight and suppress all private exception details."""
    parser = argparse.ArgumentParser()
    for option in ("checkouts", "profiles", "output", "gitleaks"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--registry", type=Path, help="Trusted external audit registry")
    parser.add_argument(
        "--execute", action="store_true", help="Run both scans after preflight"
    )
    parser.add_argument(
        "--generic-only",
        action="store_true",
        help="Permit generic detection without private identities",
    )
    args = parser.parse_args()
    try:
        return run(args)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
        RuntimeError,
    ):
        print(
            "Private certification incomplete. Check prerequisites, policies and checkout state.",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
