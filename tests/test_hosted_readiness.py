"""Release prerequisites use metadata only and fail closed on incomplete reads."""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from forge_release import hosted_readiness as readiness
from forge_release.hosted_readiness import PrerequisiteError, hosted_plan
from forge_release.provider import AccessDenied, GitHub, workflow_requirements


@pytest.fixture
def hosted(monkeypatch):
    repo = "example/widget"
    provider = Mock(repository=repo, base="repos/" + repo)
    context = Mock(
        repository=repo,
        contract_source="forge-release.toml",
        revision="a" * 40,
        policy_fingerprint="b" * 64,
        contract={"target": "main", "publication": {"workflow": "publish.yml"}},
    )
    identity = {"id": 2, "owner": {"id": 1, "type": "User"}, "permissions": {"admin": True}}
    workflow = workflow_requirements(
        {
            "jobs": {
                "publish": {
                    "permissions": {"contents": "write"},
                    "env": {
                        "ACTOR": "${{ vars.FORGE_CI_ACTOR }}",
                        "TOKEN": "${{ secrets['RELEASE_TOKEN'] }}",
                        "DEFAULT": "${{ secrets.GITHUB_TOKEN }}",
                    },
                }
            }
        }
    )
    settings = {"variables": {"FORGE_CI_ACTOR": "maintainer"}, "secrets": {"RELEASE_TOKEN": ""}}
    provider.action_settings.side_effect = lambda kind, _: settings[kind]
    responses = {
        "user": {"login": "maintainer"},
        provider.base + "/actions/permissions": {"enabled": True, "allowed_actions": "all"},
        provider.base + "/branches/main": {"name": "main", "protected": False},
    }
    monkeypatch.setattr(readiness, "request", responses.__getitem__)
    plan = {"publish.yml": {"requirements": workflow, "jobs": ["publish"]}}
    return (provider, context, identity, plan, "c" * 40), settings, responses


def test_metadata_inventory(hosted) -> None:
    args, settings, _ = hosted
    plan = hosted_plan(*args)
    assert plan["secret_names"] == ["RELEASE_TOKEN"]
    assert plan["variables"] == ["FORGE_CI_ACTOR"]
    settings["variables"]["FORGE_CI_ACTOR"] = "private-value"
    with pytest.raises(PrerequisiteError) as mismatch:
        hosted_plan(*args)
    assert "private-value" not in str(mismatch.value)
    assert mismatch.value.proposal is None


@pytest.mark.parametrize("kind", ["variables", "secrets"])
def test_missing_is_distinct_from_inaccessible(hosted, kind) -> None:
    args, settings, _ = hosted
    settings[kind].clear()
    with pytest.raises(PrerequisiteError) as missing:
        hosted_plan(*args)
    assert missing.value.finding["state"] == "missing"
    assert bool(missing.value.proposal) == (kind == "variables")
    for error, state in [(AccessDenied, "inaccessible"), (OSError, "unverifiable")]:
        args[0].action_settings.side_effect = error("sensitive provider diagnostics")
        with pytest.raises(PrerequisiteError) as denied:
            hosted_plan(*args)
        assert denied.value.finding["state"] == state
        assert denied.value.proposal is None and "sensitive" not in str(denied.value)


def test_protected_target_never_bypassed(hosted, monkeypatch) -> None:
    args, _, responses = hosted
    path = args[0].base + "/branches/main"
    responses[path]["protected"] = True
    responses[path + "/protection"] = {"required_pull_request_reviews": {}}
    monkeypatch.setattr(readiness, "pages", lambda _: [])
    with pytest.raises(PrerequisiteError, match="protected integration"):
        hosted_plan(*args)
    args[0].integrate.assert_not_called()


def test_partial_settings_are_not_absent(monkeypatch) -> None:
    response = {"total_count": 2, "secrets": [{"name": "TOKEN", "value": "never-return"}]}
    monkeypatch.setattr("forge_release.provider.request", Mock(return_value=response))
    provider = GitHub("example/product")
    with pytest.raises(ValueError, match="Partial"):
        provider.action_settings("secrets", "User")
    response["total_count"] = 1
    assert provider.action_settings("secrets", "User") == {"TOKEN": ""}


@pytest.mark.parametrize("approve", [True, False])
def test_guided_actor_configuration(hosted, approve, monkeypatch, tmp_path) -> None:
    from argparse import Namespace

    from forge_release import hosted_setup, session
    from forge_release.operations import approval

    inputs, settings, _ = hosted
    provider, context, identity, workflows, previous = inputs
    settings["variables"].clear()
    args = Namespace(
        repository=context.repository,
        action="release",
        profile="local",
        approve=None,
        json=False,
        version=None,
        branch="",
        revision="",
    )
    context.contract["certification"] = {"inputs": {}}
    context.version = "1.2.3"
    context.profile_name = "local"
    context.describe.return_value = {"revision": context.revision}
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(session, "repository_writer", lambda root: nullcontext(True))
    monkeypatch.setattr(session, "interactive", lambda _: True)
    monkeypatch.setattr(session, "dashboard_profile", lambda *a: True)
    monkeypatch.setattr(session, "resolve", Mock(return_value=context))
    monkeypatch.setattr(session, "recover_candidate", Mock())
    monkeypatch.setattr(session, "command_policy", lambda *a: (context, {}))
    monkeypatch.setattr(session.ReleaseStatus, "create", Mock(return_value=None))
    provider.identity.return_value = identity
    monkeypatch.setattr(hosted_setup, "interactive", lambda _: True)
    monkeypatch.setattr(hosted_setup, "resolve", Mock(return_value=context))
    monkeypatch.setattr(hosted_setup, "GitHub", Mock(return_value=provider))
    writes = []

    def api(endpoint, data=None):
        if endpoint == "user":
            return {"login": "maintainer"}
        assert endpoint == provider.base + "/actions/variables"
        assert data == {"name": "FORGE_CI_ACTOR", "value": "maintainer"}
        writes.append(data)
        settings["variables"][data["name"]] = data["value"]
        raise OSError("response lost")

    def inspect(*a, **kw):
        return {
            "repository_id": identity["id"],
            "owner_id": identity["owner"]["id"],
            "target_revision": previous,
            "workflows": workflows,
            "hosted": hosted_plan(provider, context, identity, workflows, previous),
        }

    def execute(request):
        inspect()
        approval(request, {"revision": context.revision})
        return {"state": "verified"}

    monkeypatch.setattr(hosted_setup, "request", api)
    check = Mock(side_effect=inspect)
    monkeypatch.setattr(hosted_setup, "preflight", check)
    if approve:
        prompt = Mock(return_value="y")
        assert session.run_session(args, execute, prompt)["state"] == "verified"
        assert prompt.call_count == 2 and args.approve is None
        assert check.call_count == 2 and len(writes) == 1
    else:
        assert session.run_session(args, execute, lambda _: "") is None
        check.assert_not_called()
        assert not writes
    provider.dispatch.assert_not_called()
    provider.integrate.assert_not_called()


def test_changed_proposal_never_writes(hosted, monkeypatch) -> None:
    from argparse import Namespace

    from forge_release import hosted_setup

    args, settings, _ = hosted
    settings["variables"].clear()
    with pytest.raises(PrerequisiteError) as blocker:
        hosted_plan(*args)
    monkeypatch.setattr(hosted_setup, "resolve", Mock(return_value=args[1]))
    monkeypatch.setattr(hosted_setup, "preflight", Mock(side_effect=blocker.value))
    write = Mock(side_effect=AssertionError("unapproved write"))
    monkeypatch.setattr(hosted_setup, "request", write)
    with pytest.raises(ValueError, match="changed during review"):
        hosted_setup.configure_actor(
            Namespace(profile="local", repository=args[1].repository), "old"
        )
    write.assert_not_called()


def test_noninteractive_setup_never_prompts() -> None:
    from argparse import Namespace

    from forge_release.hosted_setup import guided_release

    args = Namespace(json=True, approve=None, action="release")
    failure = PrerequisiteError("Variable", "missing", "Review settings")
    prompt = Mock(side_effect=AssertionError("unexpected prompt"))
    with pytest.raises(PrerequisiteError):
        guided_release(args, Mock(side_effect=failure), prompt)
    prompt.assert_not_called()


def test_required_check_must_match_the_approved_app(monkeypatch) -> None:
    provider = Mock(base="repos/example/product")
    plan = {
        "revision": "a" * 40,
        "hosted": {"branch": {"checks": [{"name": "quality", "app": 7}]}},
    }
    run = {"name": "quality", "app": {"id": 8}, "status": "completed", "conclusion": "success"}
    monkeypatch.setattr(readiness, "pages", lambda *args: [run])
    monkeypatch.setattr(readiness, "request", lambda _: {"total_count": 0, "statuses": []})
    with pytest.raises(PrerequisiteError, match="Required target checks"):
        readiness.require_checks(provider, plan)
    run["app"]["id"] = 7
    readiness.require_checks(provider, plan)


def test_dispatch_access_rejects_operator_drift(hosted, monkeypatch) -> None:
    from forge_release.preflight import verify_dispatch_access

    inputs, _, _ = hosted
    provider, context, identity, workflows, _ = inputs
    identity.update(default_branch="main")
    identity["permissions"]["push"] = True
    provider.identity.return_value = identity
    monkeypatch.setattr("forge_release.preflight.workflow_plan", lambda *args: workflows)
    plan = {
        "workflows": workflows,
        "repository_id": 2,
        "owner_id": 1,
        "default_branch": "main",
        "hosted": dict(hosted_plan(*inputs), operator="other"),
    }
    with pytest.raises(ValueError, match="prerequisites changed"):
        verify_dispatch_access(provider, context, plan)
    provider.dispatch.assert_not_called()
