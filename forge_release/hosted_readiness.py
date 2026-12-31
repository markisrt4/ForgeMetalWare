"""Read hosted release prerequisites without transporting secrets into release plans."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import quote

from forge_core.ecosystem import Record
from forge_release.discovery import BUILTIN, ReleaseContext
from forge_release.evidence import fingerprint
from forge_release.provider import AccessDenied, GitHub, pages, request
from forge_release.registry import valid_repository


class PrerequisiteError(ValueError):
    """A safe, actionable blocker for plain, JSON and interactive reporting."""

    def __init__(self, check: str, state: str, action: str, *, proposal: Record | None = None):
        self.finding = {"check": check, "state": state, "recommended_action": action}
        self.proposal = proposal
        super().__init__(f"{check} ({state}). {action}")


@contextmanager
def inspecting(check: str) -> Iterator[None]:
    """Never infer absence from an inaccessible resource or disclose raw responses."""
    try:
        yield
    except PrerequisiteError:
        raise
    except AccessDenied:
        raise PrerequisiteError(
            check, "inaccessible", "Use an authorized account to verify"
        ) from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        raise PrerequisiteError(
            check, "unverifiable", "Verify hosted visibility and retry"
        ) from None


def branch_policy(provider: GitHub, target: str, integrating: bool) -> Record:
    """Bind the effective target protections without relying on administrator bypass."""
    ref = quote(target, safe="")
    branch = request(f"{provider.base}/branches/{ref}")
    if branch["name"] != target or type(branch["protected"]) is not bool:
        raise ValueError("Unknown branch protection state")
    if not branch["protected"]:
        return {"protected": False}
    classic = request(f"{provider.base}/branches/{ref}/protection")
    rules = pages(f"{provider.base}/rules/branches/{ref}")
    if not isinstance(classic, dict) or not classic or not isinstance(rules, list):
        raise ValueError("Incomplete protection inventory")
    blocked = (
        classic.get("required_pull_request_reviews") is not None
        or classic.get("restrictions") is not None
        or classic.get("lock_branch", {}).get("enabled")
        or classic.get("required_signatures", {}).get("enabled")
    )
    status_policy = classic.get("required_status_checks") or {}
    checks = status_policy.get("checks", [])
    required = {(entry["context"], entry.get("app_id")) for entry in checks}
    for name in status_policy.get("contexts", []):
        if not any(key == name for key, _ in required):
            required.add((name, None))
    for rule in rules:
        if rule["type"] == "required_status_checks":
            for item in rule["parameters"]["required_status_checks"]:
                required.add((item["context"], item.get("integration_id")))
        elif rule["type"] not in {
            "deletion",
            "creation",
            "non_fast_forward",
            "required_linear_history",
        }:
            blocked = True
    if integrating and blocked:
        raise PrerequisiteError(
            "Target protection", "blocked", "Use the repository's protected integration process"
        )
    return {
        "protected": True,
        "policy": fingerprint({"classic": classic, "rules": rules}),
        "checks": [{"name": n, "app": a} for n, a in sorted(required, key=str)],
    }


def require_checks(provider: GitHub, plan: Record) -> None:
    """Resolve required checks only after qualification and before moving the target."""
    required = plan["hosted"]["branch"].get("checks", [])
    if not required:
        return
    with inspecting("Required target checks"):
        base = f"{provider.base}/commits/{plan['revision']}"
        runs = pages(base + "/check-runs?filter=latest", "check_runs")
        statuses = request(base + "/status?per_page=100")
        if statuses["total_count"] != len(statuses["statuses"]):
            raise ValueError("Incomplete commit statuses")
        for rule in required:
            name, app = rule["name"], rule["app"]
            results = [
                r["status"] == "completed" and r["conclusion"] == "success"
                for r in runs
                if r["name"] == name and (app in (None, -1) or r["app"]["id"] == app)
            ]
            if app in (None, -1):
                results.extend(
                    s["state"] == "success" for s in statuses["statuses"] if s["context"] == name
                )
            if not results or not all(results):
                raise PrerequisiteError(
                    "Required target checks", "blocked", "Complete required checks on this revision"
                )


def hosted_plan(
    provider: GitHub, context: ReleaseContext, identity: Record, workflows: Record, previous: str
) -> Record:
    """Collect stable authorization facts, excluding values of opaque settings."""
    contract = context.contract
    builtin = context.contract_source == BUILTIN
    with inspecting("Authenticated operator"):
        actor = request("user")["login"]
        if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{0,38}", actor):
            raise ValueError("Invalid actor")
    with inspecting("Actions permissions"):
        permissions = request(provider.base + "/actions/permissions")
        if permissions["enabled"] is not True:
            raise PrerequisiteError("Actions", "blocked", "Review the authorized workflow policy")
        mode = permissions["allowed_actions"]
        external = {
            action
            for workflow in workflows.values()
            for action in workflow.get("requirements", {}).get("external", [])
        }
        if mode == "selected" and external:
            allowed = request(provider.base + "/actions/permissions/selected-actions")
            if allowed["github_owned_allowed"] is True:
                external -= {"actions", "github"}
        if mode not in {"all", "local_only", "selected"} or (mode != "all" and external):
            raise PrerequisiteError(
                "Actions allowlist",
                "unverifiable",
                "Review external actions with the administrator",
            )
    with inspecting("Target protection"):
        branch = branch_policy(provider, contract["target"], previous != context.revision)
    variables: set[str] = set()
    secrets: set[str] = set()
    for workflow in workflows.values():
        requirements = workflow.get("requirements", {})
        if requirements.get("opaque"):
            raise PrerequisiteError(
                "Workflow settings", "unverifiable", "Review dynamic or environment-scoped settings"
            )
        variables.update(requirements.get("variables", []))
        secrets.update(requirements.get("secrets", []))
    if builtin:
        variables.update(("FORGE_CI_ACTOR", "FORGE_CI_DIST_REPOSITORY"))
        secrets.update(
            ("FORGE_RELEASE_TOKEN", "FORGE_RELEASE_SSH_KEY", "FORGE_RELEASE_SSH_KNOWN_HOSTS")
        )
    publication = workflows[contract["publication"]["workflow"]]
    writers = publication.get("requirements", {}).get("writers")
    if writers is not None and (
        not writers or ("publish" in publication.get("jobs", []) and "publish" not in writers)
    ):
        raise PrerequisiteError(
            "Publication permissions", "blocked", "Review the publication job's credential policy"
        )
    result: Record = {
        "operator": actor,
        "branch": branch,
        "actions": permissions["allowed_actions"],
        "variables": sorted(variables),
        "secret_names": sorted(secrets),
    }
    with inspecting("Actions secrets"):
        if secrets:
            available = provider.action_settings("secrets", identity["owner"]["type"])
            missing = secrets - available.keys()
            if missing:
                raise PrerequisiteError(
                    "Actions secrets",
                    "missing",
                    "Have a maintainer provision " + ", ".join(sorted(missing)) + " in GitHub",
                )
    with inspecting("Actions variables"):
        if not variables:
            return result
        settings = provider.action_settings("variables", identity["owner"]["type"])
        missing = variables - settings.keys()
        if any(not settings[name].strip() for name in variables - missing):
            raise PrerequisiteError(
                "Actions variables", "invalid", "Review empty required variables"
            )
        if "FORGE_CI_ACTOR" in variables - missing and settings["FORGE_CI_ACTOR"] != actor:
            raise PrerequisiteError(
                "FORGE_CI_ACTOR", "mismatch", "Authenticate as the configured FORGE_CI_ACTOR"
            )
        if "FORGE_CI_DIST_REPOSITORY" in variables - missing:
            repo = settings["FORGE_CI_DIST_REPOSITORY"]
            if not valid_repository(repo) or repo.casefold() == context.repository.casefold():
                raise PrerequisiteError(
                    "Distribution", "invalid", "Review the distribution repository"
                )
            with inspecting("Distribution repository"):
                distribution = GitHub(repo)
                remote = distribution.identity()
                if (
                    remote.get("archived")
                    or remote.get("disabled")
                    or remote["permissions"]["push"] is not True
                ):
                    raise PrerequisiteError("Distribution", "blocked", "Review distribution access")
                if builtin:
                    expected = contract["tag"].replace("{version}", context.version)
                    tag = quote(expected, safe="/")
                    refs = request(f"{distribution.base}/git/matching-refs/tags/{tag}")
                    if not isinstance(refs, list):
                        raise ValueError("Invalid distribution tag inventory")
                    if refs or any(r["tag_name"] == expected for r in distribution.releases()):
                        raise PrerequisiteError(
                            "Distribution tag", "conflict", "Inspect the original publication"
                        )
                result["distribution"] = {"repository": repo, "id": remote["id"]}
        if missing:
            proposal = None
            if missing == {"FORGE_CI_ACTOR"} and identity["permissions"].get("admin") is True:
                proposal = {
                    "repository": context.repository,
                    "repository_id": identity["id"],
                    "owner_id": identity["owner"]["id"],
                    "revision": context.revision,
                    "target_revision": previous,
                    "policy": context.policy_fingerprint,
                    "workflows": fingerprint(workflows),
                    "prerequisites": fingerprint(result),
                    "variable": "FORGE_CI_ACTOR",
                    "operator": actor,
                    "distribution": result.get("distribution"),
                }
            raise PrerequisiteError(
                "Actions variables",
                "missing",
                "Configure " + ", ".join(sorted(missing)),
                proposal=proposal,
            )
    return result
