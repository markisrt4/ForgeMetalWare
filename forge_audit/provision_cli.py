"""Entry point for the isolated audit runner's trusted provisioner."""

import json
import os
import subprocess
from pathlib import Path

from forge_audit.app_credentials import AppCredentials
from forge_audit.authorization import AuditGrant, AuditRequest, check_result
from forge_audit.checkout import checkout_repository
from forge_audit.provision import RepositoryAccess, provision


def main() -> int:
    """Resolve trusted local grants and execute a disposable audit."""
    try:
        credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
        config = json.loads((credentials / "audit-app").read_text())
        grants = json.loads((credentials / "audit-grants").read_text())
        app = AppCredentials(config["client_id"], credentials / "audit-app-key")
        request = AuditRequest(
            int(os.environ["AUDIT_INSTALLATION_ID"]),
            int(os.environ["AUDIT_REPOSITORY_ID"]),
            os.environ["AUDIT_HEAD_SHA"],
            os.environ["AUDIT_SCOPE"],
            os.environ.get("AUDIT_BASE_SHA") or None,
        )

        def resolve(installation: int, repository: int) -> RepositoryAccess:
            """Resolve access from administrator-controlled immutable ID mappings."""
            entry = grants[str(installation)][str(repository)]
            scopes = entry["scopes"]
            if not isinstance(scopes, list) or not all(
                isinstance(scope, str) for scope in scopes
            ):
                raise ValueError("Invalid grant scopes")
            return RepositoryAccess(
                AuditGrant(installation, repository, frozenset(scopes)),
                entry["repository"],
            )

        status = provision(
            request,
            Path(os.environ["AUDIT_PROFILES"]),
            resolve,
            lambda access, revision, workspace: checkout_repository(
                access, revision, workspace, app.mint, app.revoke
            ),
            Path(os.environ["AUDIT_SCRATCH"]),
        )
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        status = 2
    print(check_result(status)["summary"])
    return status


if __name__ == "__main__":
    raise SystemExit(main())
