"""Downstream candidate qualification without hosted operations."""

from graphlib import CycleError
from pathlib import Path

import pytest

from forge_release.registry import release_impact

MATH = "markisrt4/libMathForge"


def registry(tmp_path: Path, *, cycle: bool = False) -> Path:
    path = tmp_path / "repositories.toml"
    path.write_text(
        "schema_version = 1\n"
        + "".join(
            f'[repositories.{key}]\nrelease = {{branch="main", pins="contract"}}\n'
            for key in ("libMathForge", "libEarthForge", "Atlas", "Unrelated")
        )
        + '[release_dependencies]\nlibEarthForge = ["libMathForge"]\nAtlas = ["libEarthForge"]\n'
        + ('libMathForge = ["Atlas"]\n' if cycle else "")
    )
    return path


def test_release_impact(tmp_path: Path) -> None:
    path = registry(tmp_path)
    earth, atlas = release_impact(path, MATH, {"libEarthForge": "ignored"})
    assert earth["direct"] and earth["policy"] == "ignored"
    assert atlas["via"] == ["libEarthForge"] and not atlas["direct"]
    assert atlas["policy"] == "required"
    for invalid in ({"Unrelated": "ignored"}, {"Atlas": "optional"}):
        with pytest.raises(ValueError):
            release_impact(path, MATH, invalid)
    with pytest.raises(CycleError):
        release_impact(registry(tmp_path, cycle=True), MATH, {})


@pytest.mark.parametrize("member", ["other", "../sdk.tar.gz", "sdk.tar.gz"])
def test_closed_candidate_archive(tmp_path: Path, member: str) -> None:
    import io
    import zipfile

    from forge_release.candidate_assets import unpack

    plan = {"artifacts": [{"id": "sdk", "file": "sdk.tar.gz"}]}
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as archive:
        archive.writestr(member, b"candidate")
    if member == "sdk.tar.gz":
        unpack(body.getvalue(), tmp_path, plan)
        assert (tmp_path / member).read_bytes() == b"candidate"
    else:
        with pytest.raises(ValueError, match="inventory"):
            unpack(body.getvalue(), tmp_path, plan)
        assert not list(tmp_path.iterdir())


def test_isolated_earth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from forge_release import consumer_sandbox as sandbox

    path = registry(tmp_path)
    image = "ghcr.io/markisrt4/earth@sha256:" + "e" * 64
    with path.open("a") as out:
        out.write(
            '[repositories.libEarthForge.native_execution]\nruntime="docker"\n'
            f'image="{image}"\n[repositories.libEarthForge.candidate]\n'
            'artifact="sdk"\npackage="MathForge"\n'
        )
    plan = {"artifacts": [{"id": "sdk", "file": "math.tar.gz"}]}
    env = sandbox.environment(path, "libEarthForge", plan)
    earth = release_impact(path, MATH, {})[0]
    earth.update(environment=env, revision="a" * 40)
    run = Mock(return_value=0)
    monkeypatch.setattr(sandbox, "fetch", Mock())
    monkeypatch.setattr(sandbox, "execute_container", run)
    assert sandbox.qualify(earth, tmp_path) == 0
    command = run.call_args.args[0]
    assert image in command and "--network=none" in command and "--pull=never" in command
    assert all(arg.endswith(",readonly") for arg in command if arg.startswith("type=bind"))
    assert "math.tar.gz" in command and "MathForge" in command


@pytest.fixture
def cohort(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    from unittest.mock import Mock

    from forge_release import downstream

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(
        downstream, "materialize", Mock(return_value={"assets": [{"sha256": "a" * 64}]})
    )
    rows = release_impact(registry(tmp_path), MATH, {})
    for item in rows:
        item.update(revision="c" * 40, environment={"image": "sha256:" + "d" * 64})
    return dict(
        repository=MATH,
        repository_id=1,
        owner_id=2,
        source="release/1.0.0",
        target="main",
        revision="b" * 40,
        version="1.0.0",
        tag="v1.0.0",
        engine_version="0.12.13",
        contract_digest="f" * 64,
        policy_fingerprint="e" * 64,
        workflows={},
        consumer_plan=rows,
        candidate_archive={"run_id": 42, "digest": "sha256:" + "8" * 64},
        consumer_qualification={"workflow": "quality.yml"},
    )


def test_resume_consumer_checkpoint(cohort: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from forge_release import downstream

    runner = Mock(side_effect=[0, KeyboardInterrupt, 1, 0])
    monkeypatch.setattr(downstream, "qualify", runner)
    provider = Mock()
    with pytest.raises(KeyboardInterrupt):
        downstream.check_consumers(provider, cohort)
    with pytest.raises(ValueError):
        downstream.require_evidence(cohort)
    assert downstream.check_consumers(provider, cohort)["state"] == "failed"
    with pytest.raises(ValueError):
        downstream.require_evidence(cohort)
    report = downstream.check_consumers(provider, cohort)
    assert report == downstream.check_consumers(provider, cohort)
    assert [c.args[0]["repository"].split("/")[1] for c in runner.call_args_list] == [
        "libEarthForge",
        "Atlas",
        "Atlas",
        "Atlas",
    ]
    provider.dispatch.assert_not_called()


@pytest.mark.parametrize("change", ["producer", "revision", "image", "digest", "policy"])
def test_stale_downstream_evidence(
    cohort: dict, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from unittest.mock import Mock

    from forge_release import downstream
    from forge_release.operations import authorization

    monkeypatch.setattr(downstream, "qualify", Mock(return_value=0))
    token = authorization("release", MATH, cohort)
    downstream.check_consumers(Mock(), cohort)
    earth = cohort["consumer_plan"][0]
    if change == "producer":
        cohort["revision"] = "9" * 40
    elif change == "digest":
        cohort["candidate_archive"]["digest"] = "sha256:" + "7" * 64
    elif change == "image":
        earth["environment"]["image"] = "sha256:" + "1" * 64
    elif change == "revision":
        earth["revision"] = "9" * 40
    else:
        earth["policy"] = "ignored"
    assert authorization("release", MATH, cohort) != token
    with pytest.raises(ValueError):
        downstream.require_evidence(cohort)


@pytest.mark.parametrize("mode", ["required", "advisory", "deferred", "ignored"])
def test_consumer_policy(cohort: dict, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    from unittest.mock import Mock

    from forge_release import downstream

    cohort["consumer_plan"][0]["policy"] = mode
    cohort["consumer_plan"][1]["policy"] = "deferred"
    runner = Mock(return_value=1)
    monkeypatch.setattr(downstream, "qualify", runner)
    monkeypatch.setattr(
        downstream,
        "impact",
        lambda provider, plan: {
            "consumer_plan": plan["consumer_plan"],
            "candidate_archive": plan["candidate_archive"],
        },
    )
    provider = Mock()
    result = downstream.check_consumers(provider, cohort)
    if mode == "required":
        assert result["state"] == "failed"
        with pytest.raises(ValueError):
            downstream.dispatch_inputs(provider, cohort)
    else:
        assert downstream.dispatch_inputs(provider, cohort)["candidate_run"] == "42"
        assert result["consumers"][0]["state"] == ("failed" if mode == "advisory" else mode)
    assert runner.call_count == int(mode in {"required", "advisory"})


def test_reject_rebuilt_payload() -> None:
    from forge_release.artifact_metadata import MANIFEST
    from forge_release.hosted_artifacts import check_candidate

    with pytest.raises(ValueError, match="Payload differs"):
        check_candidate(
            {"consumer_qualification": {}, "candidate_digest": "0" * 64},
            {MANIFEST: b'{"artifacts":[{"sha256":"changed"}]}'},
        )


def test_required_failure_stops_integration(cohort: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from argparse import Namespace
    from unittest.mock import Mock

    from forge_release import downstream, orchestrate, product_certification

    provider = Mock()
    cohort.update(
        target_revision="4" * 40,
        execution_supported=True,
        qualification=["quality.yml"],
        publication={"workflow": "publish.yml"},
    )
    context = Mock(version=cohort["version"], contract={"certification": {"inputs": {}}})
    args = Namespace(
        repository=MATH,
        action="release",
        branch=cohort["source"],
        revision=cohort["revision"],
        json=True,
        approve="reviewed",
    )
    monkeypatch.setattr(product_certification, "resume_product", Mock(return_value=None))
    monkeypatch.setattr(orchestrate, "preflight", Mock(return_value=cohort))
    monkeypatch.setattr(orchestrate, "checkout", Mock(return_value=args.revision))
    monkeypatch.setattr(orchestrate, "approval", Mock(return_value="reviewed"))
    monkeypatch.setattr(orchestrate, "revalidate", Mock())
    monkeypatch.setattr(orchestrate, "require_local", Mock())
    monkeypatch.setattr(orchestrate, "gate", Mock())
    monkeypatch.setattr(orchestrate, "publish_and_certify", Mock())
    monkeypatch.setattr(
        orchestrate,
        "qualification_plan",
        Mock(
            return_value={
                "local": "verified",
                "hosted": [{"workflow": "quality.yml", "state": "verified", "run_id": 42}],
            }
        ),
    )
    monkeypatch.setattr(downstream, "qualify", Mock(return_value=1))
    result = orchestrate.qualify_and_integrate(provider, args, {}, context=context)
    assert result["state"] == "failed" and result["stage"] == "markisrt4/libEarthForge"
    provider.guarded_ref.assert_not_called()
    provider.dispatch.assert_not_called()
    orchestrate.publish_and_certify.assert_not_called()


def test_downstream_checkpoint_rollback(cohort: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Removing a later failure must not reauthorize an earlier passing cohort."""
    from contextlib import closing
    from unittest.mock import Mock

    from forge_release import downstream
    from forge_release.evidence import database

    monkeypatch.setattr(downstream, "qualify", Mock(side_effect=[0, 0, 1]))
    provider = Mock()
    downstream.check_consumers(provider, cohort)
    changed = dict(cohort, revision="7" * 40)
    assert downstream.check_consumers(provider, changed)["state"] == "failed"
    with closing(database()) as db, db:
        db.execute(
            "DELETE FROM observations WHERE rowid = "
            "(SELECT MAX(rowid) FROM observations WHERE kind='release-downstream')"
        )
    with pytest.raises(ValueError, match="authentication"):
        downstream.require_evidence(cohort)
    provider.dispatch.assert_not_called()
