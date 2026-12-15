"""Command-line interface for repository privacy audits."""

import argparse
import hashlib
import os
import subprocess
from collections import Counter
from pathlib import Path

from forge_audit.binary import inspect_binary
from forge_audit.git_scope import changed_paths, git_bytes, historical_blobs
from forge_audit.metadata import commit_records
from forge_audit.policy import Policy, load_policy, safe_path
from forge_audit.profiles import repository_policy
from forge_audit.registry import repository_paths
from forge_audit.report import Record, render_registry, render_report
from forge_audit.safe_read import read_tracked
from forge_audit.scanner import scan_text
from forge_audit.secrets import scan_secrets


def main() -> int:
    """Scan tracked regular text files and report redacted candidates."""
    parser = argparse.ArgumentParser(prog="forge-audit")
    parser.add_argument("command", choices=["scan"])
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--full", action="store_true")
    scope.add_argument("--changed", action="store_true")
    scope.add_argument("--history", "--all-refs", action="store_true")
    parser.add_argument("--base", default="HEAD^")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    policies = parser.add_mutually_exclusive_group()
    policies.add_argument("--policy", type=Path)
    policies.add_argument("--profile-dir", type=Path)
    parser.add_argument("--all-repositories", type=Path, metavar="REGISTRY")
    parser.add_argument("--checkout-root", type=Path)
    parser.add_argument("--commit-metadata", action="store_true")
    parser.add_argument("--format", choices=["jsonl", "json", "sarif"], default="jsonl")
    parser.add_argument("--gitleaks-config", type=Path)
    args = parser.parse_args()
    try:
        policy = load_policy(args.policy)
    except (OSError, TypeError, ValueError):
        parser.error("Unable to load trusted audit policy")
    if args.all_repositories is not None:
        if policy.exceptions:
            parser.error("Scoped exceptions require a single repository")
        if args.checkout_root is None:
            parser.error("--checkout-root is required for registry scanning")
        try:
            roots = repository_paths(args.all_repositories, args.checkout_root)
        except (OSError, TypeError, ValueError):
            parser.error("Unable to load trusted repository registry")
        if args.profile_dir is not None and any(
            args.profile_dir.resolve().is_relative_to(root.resolve()) for root in roots
        ):
            parser.error("Profile directory must be outside all scanned checkouts")
        reports = []
        identities = tuple(os.environ.get("FORGE_AUDIT_IDENTITIES", "").splitlines())
        for root in roots:
            try:
                selected = (
                    repository_policy(args.profile_dir, root)
                    if args.profile_dir
                    else policy
                )
            except (OSError, TypeError, ValueError):
                status, report = 2, render_report([], 1, None, args.format)
            else:
                status, report = scan_repository(args, root, selected)
            reports.append((safe_path(root.name, identities), status, report))
        print(render_registry(reports, args.format))
        return max((status for _, status, _ in reports), default=2)
    root = args.repo.resolve()
    if args.profile_dir is not None:
        try:
            policy = repository_policy(args.profile_dir, root)
        except (OSError, TypeError, ValueError):
            parser.error("Unable to load trusted repository profile")
    status, report = scan_repository(args, root, policy)
    print(report)
    return status


def scan_repository(
    args: argparse.Namespace, root: Path, policy: Policy
) -> tuple[int, str]:
    """Scan a single repository using the selected policy and scope."""
    identities = tuple(os.environ.get("FORGE_AUDIT_IDENTITIES", "").splitlines())
    entries: list[tuple[str | None, bytes]]
    try:
        top_level = git_bytes(root, "rev-parse", "--show-toplevel")
        actual_root = Path(os.fsdecode(top_level.removesuffix(b"\n"))).resolve()
        if actual_root != root.resolve():
            raise ValueError("Audit requires a repository root")
        if (args.history or args.commit_metadata) and git_bytes(
            root, "rev-parse", "--is-shallow-repository"
        ).strip() != b"false":
            raise ValueError("Complete history requires a non-shallow checkout")
        if args.history:
            entries = [(oid, path) for oid, path in historical_blobs(root)]
        elif args.changed:
            entries = [(None, path) for path in changed_paths(root, args.base)]
        else:
            paths = git_bytes(root, "ls-files", "-z").split(b"\0")
            entries = [(None, path) for path in sorted(set(paths))]
    except (OSError, subprocess.CalledProcessError, ValueError):
        return 2, render_report([], 1, None, args.format)
    records: list[Record] = []
    omissions: Counter[str] = Counter()
    failed = False
    for oid, raw_path in entries:
        if not raw_path:
            continue
        try:
            if oid == "":
                omissions["unsupported_entry"] += 1
                continue
            if oid is not None:
                size = int(git_bytes(root, "cat-file", "-s", oid))
                if size > 8 * 1024 * 1024:
                    omissions["oversized"] += 1
                    continue
                content = git_bytes(root, "cat-file", "blob", oid)
            elif args.changed:
                spec = "HEAD:" + os.fsdecode(raw_path)
                entry = git_bytes(
                    root,
                    "--literal-pathspecs",
                    "ls-tree",
                    "-z",
                    "HEAD",
                    "--",
                    os.fsdecode(raw_path),
                )
                if not entry.startswith((b"100644 blob ", b"100755 blob ")):
                    omissions["unsupported_entry"] += 1
                    continue
                size = int(git_bytes(root, "cat-file", "-s", spec))
                if size > 8 * 1024 * 1024:
                    omissions["oversized"] += 1
                    continue
                content = git_bytes(root, "cat-file", "blob", spec)
            else:
                content = read_tracked(root, raw_path)
            if content.startswith(
                (
                    b"version https://git-lfs.github.com/spec/v1\n",
                    b"version https://git-lfs.github.com/spec/v1\r\n",
                )
            ):
                omissions["lfs_pointer"] += 1
                continue
            binary_findings = inspect_binary(content)
            if binary_findings is not None:
                findings = binary_findings
            else:
                if content.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
                    encoding = "utf-32"
                elif content.startswith((b"\xff\xfe", b"\xfe\xff")):
                    encoding = "utf-16"
                elif b"\0" in content:
                    omissions["unsupported_binary"] += 1
                    continue
                else:
                    encoding = "utf-8-sig"
                findings = scan_text(content.decode(encoding), identities)
        except (OSError, UnicodeError, ValueError, subprocess.CalledProcessError):
            omissions["unreadable_or_unsupported"] += 1
            continue
        fingerprint = hashlib.sha256(content).hexdigest()
        for finding in findings:
            if finding.detector in policy.disabled_detectors:
                continue
            if not args.history and policy.allows(
                finding.detector, os.fsdecode(raw_path), finding.line, fingerprint
            ):
                continue
            failed = failed or policy.fails(finding.severity)
            records.append(
                Record(
                    finding.line,
                    finding.detector,
                    finding.severity,
                    safe_path(os.fsdecode(raw_path), identities),
                    oid,
                )
            )
    if args.commit_metadata:
        try:
            for record in commit_records(root, identities):
                if record.detector not in policy.disabled_detectors:
                    records.append(record)
                    failed = failed or policy.fails(record.severity)
        except (OSError, ValueError, subprocess.CalledProcessError):
            omissions["metadata"] += 1
    secret_status = None
    if args.gitleaks_config is not None:
        secret_status = scan_secrets(
            root, history=args.history, config=args.gitleaks_config
        )
        failed = failed or secret_status == 1
    skipped = sum(omissions.values())
    status = 2 if skipped or secret_status == 2 else int(failed)
    return status, render_report(
        records, skipped, secret_status, args.format, omissions=omissions
    )


if __name__ == "__main__":
    raise SystemExit(main())
