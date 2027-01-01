"""Recover release identity without recovering authority to perform an operation."""

import re
from pathlib import Path

from forge_core.ecosystem import Record, profile
from forge_release.discovery import (
    BUILTIN,
    choose_match,
    enrolled,
    policy_identity,
    resolve,
)
from forge_release.evidence import latest
from forge_release.milestones import historical


def release_bindings(repository: str, version: str) -> list[Record]:
    """Read only authenticated bindings in the requested repository/version scope."""
    scope = f"{repository}@{version}"
    bindings: list[Record] = []
    for kind, field in (
        ("release-session", "binding"),
        ("release-progress", "binding"),
        ("product-approval", "plan"),
        ("product-publication", "plan"),
    ):
        saved = latest(kind, scope, authenticated_only=True)
        if saved:
            bindings.append(saved.get(field, {}))
    for phase in ("integration", "qualification", "certification"):
        milestone = historical(phase, {"repository": repository, "version": version})
        if milestone:
            bindings.append(milestone.get("plan", {}))
    for binding in bindings:
        if (
            not isinstance(binding, dict)
            or binding.get("repository") != repository
            or binding.get("version") != version
            or not isinstance(binding.get("profile"), str)
            or not binding["profile"]
            or not re.fullmatch("[0-9a-f]{40}", str(binding.get("revision", "")))
            or not re.fullmatch("[0-9a-f]{64}", str(binding.get("contract_digest", "")))
        ):
            raise ValueError("Invalid authenticated release identity")
    return bindings


def recover_profile(
    repository: str,
    bindings: list[Record],
    override: str | None,
    *,
    interactive: bool,
    root: Path | None = None,
    fresh: bool = False,
) -> str:
    """Match a complete local candidate or a hosted distribution's original policy."""
    matches: dict[str, Record] = {}
    for binding in bindings:
        key = binding["profile"]
        if override and key != override:
            continue
        try:
            if root is not None:
                context = resolve(root, key, repository)
                context.require_enrollment()
                # Fresh distribution planning never inherits candidate approval.
                ignored = (
                    {"revision", "engine_version"}
                    if fresh and context.contract_source == BUILTIN
                    else set()
                )
                if any(
                    binding.get(k) != v
                    for k, v in context.describe().items()
                    if k not in ignored
                ):
                    continue
                policy = context.policy
            else:
                policy = profile(key)
                digest = binding.get("contract_digest")
                if (
                    not enrolled(policy, repository)
                    or policy.get("distribution") != repository
                    or binding.get("distribution") != repository
                    or binding.get("contract_source") != BUILTIN
                    or not isinstance(digest, str)
                    or binding.get("policy_fingerprint")
                    != policy_identity(key, policy, repository, digest, BUILTIN)
                ):
                    continue
        except (ValueError, OSError):
            continue
        matches[key] = policy
    if not matches:
        raise ValueError("No profile matches the authenticated release identity")
    key, selected = choose_match(repository, dict(sorted(matches.items())), interactive=interactive)
    if profile(key) != selected:
        raise ValueError("Selected profile changed during recovery")
    return key
