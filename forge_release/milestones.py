"""Authenticated historical release observations, separate from live qualification."""

import hmac

from forge_core.ecosystem import Record, location
from forge_release.evidence import latest, record, secret, signature


def save_phase(phase: str, plan: Record, **details: object) -> None:
    """Bind durable evidence to a single release identity and phase."""
    body = {"phase": phase, "plan": plan, **details}
    record(
        "release-" + phase,
        plan["repository"] + "@" + plan["version"],
        dict(body, seal=signature(body, secret())),
    )


def historical(phase: str, plan: Record) -> Record:
    """Read history without creating a key or renewing expired local validation."""
    data = latest("release-" + phase, plan["repository"] + "@" + plan["version"])
    data.pop("observed", None)
    seal = data.pop("seal", None)
    if not isinstance(seal, str):
        return {}
    try:
        expected = signature(data, secret(location() / "qualification.key"))
    except (OSError, ValueError):
        return {}
    if not hmac.compare_digest(expected.encode(), seal.encode()) or data.get("phase") != phase:
        return {}
    return data


def history(phase: str, plan: Record) -> Record:
    """Match signed evidence only to this exact revision and policy."""
    data = historical(phase, plan)
    if not data:
        return {}
    keys = (
        "repository",
        "version",
        "tag",
        "revision",
        "target",
        "contract_digest",
        "policy_fingerprint",
    )
    return data if all(data["plan"][key] == plan[key] for key in keys) else {}
