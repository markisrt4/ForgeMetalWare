"""Audit registry policy without changing repository authorization."""

from pathlib import Path

from forge_ci.native_container import execution_policy
from forge_ci.registry import (
    _repositories,
    documentation_profile,
    permits,
    quality_extras,
    quality_setup,
    release_targets,
    static_profile,
    valid_repository,
)


def audit(path: Path) -> list[dict[str, str]]:
    """Report malformed entries and incompatible policy without mutation."""
    findings: list[dict[str, str]] = []
    for name, entry in sorted(_repositories(path).items()):
        try:
            if not valid_repository(f"owner/{name}") or not isinstance(entry, dict):
                raise ValueError("Invalid repository entry")
            adapter = entry.get("adapter")
            if adapter not in {"python", "native", "android", "yocto", "web"}:
                raise ValueError("Unsupported adapter")
            for key in ("enabled", "agent_dispatch", "native_validation"):
                if key in entry and type(entry[key]) is not bool:
                    raise ValueError(f"{key} must be a boolean")
            for key in ("branches", "agent_branches"):
                if key in entry and (
                    not isinstance(entry[key], list)
                    or not all(isinstance(item, str) and item for item in entry[key])
                ):
                    raise ValueError(f"Invalid {key}")
            permits(path, name, "feature/audit")
            permits(path, name, "feature/audit", agent=True)
            if adapter == "native" and "static" in entry:
                static_profile(path, name)
            if adapter == "python":
                static_profile(path, name)
                documentation_profile(path, name)
                quality_extras(path, name)
                quality_setup(path, name)
            if adapter == "native" or entry.get("native_validation") is True:
                execution_policy(path, name)
        except (TypeError, ValueError) as exc:
            findings.append({"repository": name, "error": str(exc)})
    try:
        release_targets(path, "owner")
    except (TypeError, ValueError) as exc:
        findings.append({"repository": "<release policy>", "error": str(exc)})
    return findings
