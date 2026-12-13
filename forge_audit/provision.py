"""Prepare disposable audit checkouts through trusted provisioning adapters."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from forge_audit.authorization import AuditGrant, AuditRequest, authorize
from forge_audit.runner import run


@dataclass(frozen=True)
class RepositoryAccess:
    """Independently resolved repository identity and authorized scopes."""

    grant: AuditGrant
    repository: str


def provision(
    request: AuditRequest,
    profiles: Path,
    resolve_access: Callable[[int, int], RepositoryAccess],
    checkout: Callable[
        [RepositoryAccess, AuditRequest, Path], AbstractContextManager[Path]
    ],
    scratch: Path,
) -> int:
    """Authorize before checkout and remove disposable state on every exit."""
    try:
        access = resolve_access(request.installation_id, request.repository_id)
        authorize(request, access.grant, profiles)
        with TemporaryDirectory(prefix="forge-audit-", dir=scratch) as directory:
            root = Path(directory).resolve()
            with checkout(access, request, root) as prepared:
                prepared = prepared.resolve(strict=True)
                if prepared == root or not prepared.is_relative_to(root):
                    return 2
                return run(request, access.grant, profiles, prepared)
    except (OSError, ValueError, KeyError):
        return 2
