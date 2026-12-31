"""Release prerequisites use metadata only and fail closed on incomplete reads."""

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
def test_guided_actor_configuration(hosted, approve, monkeypatch) -> None:
    from argparse import Namespace

    from forge_release import hosted_setup
    from forge_release.operations import ApprovalRequired

    inputs, settings, _ = hosted
    provider, context, identity, workflows, previous = inputs
    settings["variables"].clear()
    args = Namespace(repository=context.repository, action="release", profile="local", approve=None)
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
            "hosted": hosted_plan(provider, context, identity, workflows, previous),
        }

    def execute(request):
        assert request.approve is None
        inspect()
        raise ApprovalRequired("Separate release approval")

    monkeypatch.setattr(hosted_setup, "request", api)
    check = Mock(side_effect=inspect)
    monkeypatch.setattr(hosted_setup, "preflight", check)
    if approve:
        with pytest.raises(ApprovalRequired, match="Separate release"):
            hosted_setup.guided_release(args, execute, lambda _: "y")
        assert check.call_count == 2 and len(writes) == 1
    else:
        assert hosted_setup.guided_release(args, execute, lambda _: "") is None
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
        hosted_setup.configure_actor(Namespace(profile="local", repository=args[1].repository), "old")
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
