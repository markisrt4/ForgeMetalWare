"""Backend-independent execution reservation contracts."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ExecutionKey:
    """Identify an immutable execution within a capability and tenant."""

    capability: str
    installation_id: int
    repository_id: int
    sha: str
    scope: str
    base_sha: str = ""


@dataclass(frozen=True)
class ExecutionTenant:
    """Identify the authorized capability and repository boundary."""

    capability: str
    installation_id: int
    repository_id: int


class ExecutionStore(Protocol):
    """Persist reservations and confirmed external workflow receipts."""

    def reserve(self, key: ExecutionKey) -> tuple[str, bool]:
        """Return a correlation identifier and whether it was newly reserved."""
        ...

    def record_run(
        self, tenant: ExecutionTenant, correlation: str, run_id: int
    ) -> None:
        """Record an immutable external execution receipt."""
        ...

    def receipt(self, tenant: ExecutionTenant, correlation: str) -> int | None:
        """Return a confirmed receipt or None for a pending reservation."""
        ...
