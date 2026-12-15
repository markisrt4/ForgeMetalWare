"""Run an audit against a prepared checkout without publishing findings."""

import argparse
import os
import subprocess
from pathlib import Path

from forge_audit.authorization import AuditGrant, AuditRequest, authorize, check_result
from forge_audit.cli import scan_repository
from forge_audit.git_scope import git_bytes
from forge_audit.policy import load_policy
from forge_audit.private_reports import expire, retain


def run(
    request: AuditRequest,
    grant: AuditGrant,
    profiles: Path,
    checkout: Path,
) -> int:
    """Verify the trusted request and scan without emitting private findings."""
    try:
        root = checkout.resolve(strict=True)
        profile = authorize(request, grant, profiles)
        if profile.resolve().is_relative_to(root):
            return 2
        if git_bytes(root, "rev-parse", "HEAD").strip() != request.sha.encode():
            return 2
        if git_bytes(root, "status", "--porcelain", "--untracked-files=all").strip():
            return 2
        if (
            request.base_sha is not None
            and git_bytes(
                root, "rev-parse", "--verify", request.base_sha + "^{commit}"
            ).strip()
            != request.base_sha.encode()
        ):
            return 2
        policy = load_policy(profile)
        secrets_config = os.environ.get("AUDIT_GITLEAKS_CONFIG")
        config = Path(secrets_config).resolve(strict=True) if secrets_config else None
        if config is not None and config.is_relative_to(root):
            return 2
        args = argparse.Namespace(
            history=request.scope == "history",
            changed=request.scope == "changed",
            base=request.base_sha,
            commit_metadata=request.scope == "history",
            format="json",
            gitleaks_config=config,
        )
        status, report = scan_repository(args, root, policy)
        reports = os.environ.get("AUDIT_REPORT_ROOT")
        if reports:
            destination = Path(reports).resolve(strict=True)
            if destination != Path(reports).absolute() or destination.is_relative_to(
                root
            ):
                return 2
            retain(destination, request, os.environ.get("AUDIT_REQUEST_ID", ""), report)
            if "AUDIT_RETENTION_DAYS" in os.environ:
                expire(
                    destination
                    / str(request.installation_id)
                    / str(request.repository_id),
                    int(os.environ["AUDIT_RETENTION_DAYS"]),
                )
    except (OSError, TypeError, ValueError, subprocess.CalledProcessError):
        return 2
    return status


def main() -> int:
    """Consume trusted runner configuration and print only a fixed public summary."""
    try:
        request = AuditRequest(
            int(os.environ["AUDIT_INSTALLATION_ID"]),
            int(os.environ["AUDIT_REPOSITORY_ID"]),
            os.environ["AUDIT_HEAD_SHA"],
            os.environ["AUDIT_SCOPE"],
            os.environ.get("AUDIT_BASE_SHA") or None,
        )
        grant = AuditGrant(
            int(os.environ["AUDIT_GRANTED_INSTALLATION_ID"]),
            int(os.environ["AUDIT_GRANTED_REPOSITORY_ID"]),
            frozenset(os.environ["AUDIT_GRANTED_SCOPES"].split(",")),
        )
        status = run(
            request,
            grant,
            Path(os.environ["AUDIT_PROFILES"]),
            Path(os.environ["AUDIT_CHECKOUT"]),
        )
    except (KeyError, ValueError, OSError):
        status = 2
    print(check_result(status)["summary"])
    return status


if __name__ == "__main__":
    raise SystemExit(main())
