"""Simulate a proposed forge-platform adapter without network or publication."""

import argparse
import hashlib
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_release import product_publication as product
from forge_release import release_assets as assets
from forge_release.console import options
from forge_release.evidence import latest
from forge_release.operations import ApprovalRequired
from forge_release.readiness import workflow_plan

REPO = "markisrt4/forge-platform"
SHA = "c163140" + "a" * 33
VERSION = "0.2.0"
TAG = "platform/0.2.0"
WORKFLOW = "ship-platform.yml"
FILES = {
    "wheel": "forge_platform-0.2.0-py3-none-any.whl",
    "source": "forge_platform-0.2.0.tar.gz",
    "native": "sdk-0.2.0-linux.tar.gz",
}


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


@pytest.fixture
def hosted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, dict, dict]:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    plan = {
        "repository": REPO,
        "engine_version": "0.12.11",
        "repository_id": 3,
        "owner_id": 2,
        "version": VERSION,
        "tag": TAG,
        "revision": SHA,
        "target": "stable",
        "source": "feature/graphics-infrastructure",
        "target_revision": SHA,
        "contract_digest": "c" * 64,
        "policy_fingerprint": "a" * 64,
        "qualification": ["forge-quality.yml"],
        "publication": {
            "workflow": WORKFLOW,
            "inputs": {
                "request_id": "ticket",
                "revision": "commit",
                "version": "version",
                "publish": "confirm",
            },
        },
        "workflows": {WORKFLOW: {"definition_sha": "b" * 40, "id": 9, "correlated": True}},
        "artifacts": [{"id": k, "file": v} for k, v in FILES.items()],
        "publication_supported": True,
        "downstream": None,
    }
    identity = {"full_name": REPO, "id": 3, "owner": {"id": 2}}
    row = {
        "repository": identity,
        "head_repository": identity,
        "id": 17,
        "workflow_id": 9,
        "path": ".github/workflows/" + WORKFLOW,
        "head_sha": SHA,
        "head_branch": "stable",
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 1,
    }
    provider = Mock(repository=REPO, base="repos/" + REPO)
    provider.identity.return_value = identity
    provider.branch_revision.return_value = SHA
    provider.run.return_value = row
    provider.runs.return_value = []
    provider.releases.return_value = []
    provider.definition.return_value = {"definition_sha": "b" * 40}
    monkeypatch.setattr(product, "workflow_schema", Mock())
    monkeypatch.setattr(product, "request", Mock(return_value=[]))

    def dispatch(workflow, branch, inputs):
        row["display_title"] = "Forge publication / " + inputs["ticket"]
        return 17

    provider.dispatch.side_effect = dispatch
    context = Mock(
        repository=REPO,
        source=plan["source"],
        version=VERSION,
        revision=SHA,
        contract_source="forge-release.toml",
    )
    context.describe.side_effect = lambda: dict(plan)
    monkeypatch.setattr(product, "resolve", Mock(return_value=context))
    monkeypatch.setattr(product, "GitHub", Mock(return_value=provider))
    monkeypatch.setattr(product, "preflight", Mock(side_effect=lambda *a, **kw: dict(plan)))
    monkeypatch.setattr(
        product,
        "qualification_plan",
        Mock(return_value={"local": "verified", "hosted": [{"state": "verified", "run_id": 6}]}),
    )
    monkeypatch.setattr(product, "require_local", Mock())
    monkeypatch.setattr(product, "require_historical_local", Mock())
    monkeypatch.setattr(product, "gate", Mock())
    monkeypatch.setattr(
        product, "verify_assets", Mock(return_value={"release_id": 20, "tag_revision": SHA})
    )
    return provider, plan, row


def approved() -> argparse.Namespace:
    args = options(["publish-only", "--json"])
    with pytest.raises(ApprovalRequired) as exc:
        product.publish_product(args)
    args.approve = exc.value.token
    return args


def test_only_publish_integrated_candidate(hosted) -> None:
    provider, plan, _row = hosted
    args = approved()
    provider.dispatch.assert_not_called()
    result = product.publish_product(args)
    assert result["publication"] == "publication-verified" and result["certification"] == "pending"
    assert result["run_id"] == 17 and result["release_id"] == 20
    provider.dispatch.assert_called_once_with(
        WORKFLOW,
        "stable",
        {"ticket": result["request"], "commit": SHA, "version": VERSION, "confirm": True},
    )
    product.publish_product(args)
    for key in ("contract_digest", "policy_fingerprint", "revision"):
        old = plan[key]
        plan[key] = "d" * len(old)
        with pytest.raises(ValueError, match="Changed"):
            product.publish_product(args)
        plan[key] = old
    provider.dispatch.assert_called_once()
    provider.integrate.assert_not_called()


@pytest.mark.parametrize("interrupt", [False, True])
def test_reconcile_uncertain(hosted, interrupt: bool) -> None:
    provider, _plan, row = hosted
    args = approved()
    provider.dispatch.side_effect = KeyboardInterrupt if interrupt else OSError("timeout")
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            product.publish_product(args)
    else:
        assert product.publish_product(args)["publication"] == "publication-unresolved"
    receipt = latest("product-approval", REPO + "@" + VERSION)
    row["display_title"] = "Forge publication / " + receipt["request"]
    provider.runs.return_value = [row] + [
        dict(row, id=i + 100, display_title=f"unrelated {i}") for i in range(19)
    ]
    with pytest.raises(ValueError, match="truncated"):
        product.observe_product(provider, VERSION, 1, True)
    provider.runs.return_value = [row]
    assert (
        product.observe_product(provider, VERSION, 1, True)["publication"] == "publication-verified"
    )
    provider.dispatch.assert_called_once()


@pytest.mark.parametrize(
    "key,value",
    [
        ("head_sha", "f" * 40),
        ("workflow_id", 10),
        ("head_branch", "main"),
        ("run_attempt", 2),
        ("event", "push"),
    ],
)
def test_reject_unrelated_run(hosted, key, value) -> None:
    provider, _plan, row = hosted
    row[key] = value
    with pytest.raises(ValueError, match="identity"):
        product.publish_product(approved())
    provider.dispatch.assert_called_once()


def test_changed_approval_and_target(hosted) -> None:
    provider, plan, _row = hosted
    args = approved()
    plan["workflows"][WORKFLOW]["definition_sha"] = "f" * 40
    with pytest.raises(ApprovalRequired):
        product.publish_product(args)
    plan["target_revision"] = "d" * 40
    with pytest.raises(ValueError, match="integrated"):
        product.publish_product(args)
    provider.dispatch.assert_not_called()


def test_unregistered_default_workflow(hosted) -> None:
    provider, plan, row = hosted
    contract = dict(
        plan,
        qualification=[],
        certification={"workflow": "verify.yml"},
        recovery={"workflow": "recover.yml"},
    )
    context = Mock(contract=contract, revision=SHA)
    provider.workflows.return_value = [{"path": row["path"], "id": 9, "state": "active"}]
    definition = {
        "definition_sha": SHA,
        "dispatchable": True,
        "jobs": ["publish"],
        "triggers": ["workflow_dispatch"],
        "inputs": {"ticket": {}, "commit": {}, "version": {}, "confirm": {"type": "boolean"}},
    }
    provider.definition.side_effect = [definition, OSError("missing")]
    with pytest.raises(ValueError, match="Register"):
        workflow_plan(provider, context, "main", "b" * 40)
    provider.dispatch.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [
        "",
        "unexpected",
        "archive_digest",
        "foreign_run",
        "wrong_revision",
        "untrusted",
        "corrupt",
        "duplicate",
        "missing",
        "draft",
        "tag",
        "size",
        "checksums",
    ],
)
def test_anchored_assets(
    hosted, monkeypatch: pytest.MonkeyPatch, failure: str, tmp_path: Path
) -> None:
    from forge_release.materialization import install, staging, verify_local

    provider, plan, _row = hosted
    provider.releases.return_value = [
        {
            "tag_name": TAG,
            "published_at": "today",
            "draft": failure == "draft",
            "prerelease": False,
            "id": 42,
        }
    ]
    ref = {"ref": "refs/tags/" + TAG, "object": {"type": "tag", "sha": "b" * 40}}
    tag = {
        "sha": "b" * 40,
        "object": {"type": "commit", "sha": SHA if failure != "tag" else "c" * 40},
    }
    monkeypatch.setattr(assets, "request", lambda path: ref if "/git/ref/" in path else tag)
    bodies = {file: key.encode() for key, file in FILES.items()}
    manifest = {
        "schema_version": 1,
        "repository": REPO,
        "version": VERSION,
        "tag": TAG,
        "workflow": WORKFLOW,
        "revision": SHA if failure != "wrong_revision" else "d" * 40,
        "request_id": "token",
        "run_id": 17,
        "artifacts": [
            {"id": key, "file": file, "size": len(bodies[file]), "sha256": digest(bodies[file])}
            for key, file in FILES.items()
        ],
    }
    sums = "".join(f"{digest(data)}  {file}\n" for file, data in bodies.items()).encode()
    bodies[assets.CHECKSUMS] = sums * 2 if failure == "checksums" else sums
    bodies[assets.MANIFEST] = json.dumps(manifest).encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            assets.MANIFEST, b"untrusted" if failure == "untrusted" else bodies[assets.MANIFEST]
        )
    provider.artifacts.return_value = [
        {
            "name": "forge-provenance-token",
            "expired": False,
            "id": 21,
            "digest": "sha256:" + digest(buf.getvalue()),
            "size_in_bytes": len(buf.getvalue()),
        }
    ]
    if failure == "foreign_run":
        provider.artifacts.return_value[0]["workflow_run"] = {"id": 18}
    if failure == "archive_digest":
        provider.artifacts.return_value[0]["digest"] = "sha256:" + "0" * 64
    provider.download.return_value = buf.getvalue()
    rows = [
        {"id": i, "state": "uploaded", "size": len(data), "name": key}
        for i, (key, data) in enumerate(bodies.items(), 1)
    ]
    if failure == "unexpected":
        rows.append(dict(rows[0], id=99, name="unlisted.bin"))
    if failure == "duplicate":
        rows.append(rows[0])
    if failure == "missing":
        rows.pop()
    if failure == "size":
        rows[0]["size"] += 1
    if failure == "corrupt":
        bodies[FILES["wheel"]] = b"WRONG"
    monkeypatch.setattr(assets, "pages", Mock(return_value=rows))

    def read(provider, asset, *, metadata=False, sink=None):
        body = bodies[asset["name"]]
        if sink is not None:
            sink.write(body)
        return digest(body), body if metadata else b""

    monkeypatch.setattr(assets, "stream_asset", read)
    target = tmp_path / "verified"
    if failure:
        with pytest.raises(ValueError), staging(target) as stage:
            assets.verify_assets(provider, plan, 17, "token", stage=stage)
        assert not target.exists() and not list(tmp_path.glob(".forge-assets-*"))
    else:
        verified = assets.verify_assets(provider, plan, 17, "token")
        assert verified["provenance"]["verified"] and len(verified["assets"]) == 3
        with staging(target) as stage:
            assert stage is not None
            assert assets.verify_assets(provider, plan, 17, "token", stage=stage) == verified
            assert not target.exists()
            install(stage, target, verified)
        assert {p.name: p.read_bytes() for p in target.iterdir()} == bodies
        (target / "extra").touch()
        with pytest.raises(ValueError, match="inventory"):
            verify_local(target, verified)
        (target / "extra").unlink()
        (target / FILES["wheel"]).write_bytes(b"WRONG")
        with pytest.raises(ValueError, match="mismatch"):
            verify_local(target, verified)


@pytest.mark.parametrize(
    "line",
    [
        "bad",
        "a" * 64 + "  ../escape",
        "b" * 64 + "  file\n" + "b" * 64 + "  file",
        "g" * 64 + "  file",
        "",
    ],
)
def test_strict_checksums(line: str) -> None:
    with pytest.raises(ValueError):
        assets.checksums(line.encode(), {"file"})


@pytest.mark.parametrize("delta", [0, -1, 1])
def test_bounded_pipe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delta: int) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    launch = subprocess.Popen
    monkeypatch.setattr(
        assets.subprocess,
        "Popen",
        lambda cmd, **kw: launch(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x' * 4194304)"], **kw
        ),
    )
    asset = {"id": 1, "size": 4194304 + delta}
    if delta:
        with pytest.raises(ValueError):
            assets.stream_asset(Mock(), asset)
    else:
        assert assets.stream_asset(Mock(), asset) == (digest(b"x" * 4194304), b"")
    assert not list(tmp_path.iterdir())


def test_immutable_observation(hosted) -> None:
    provider, _plan, _row = hosted
    args = approved()
    product.publish_product(args)
    product.verify_assets.return_value = {"release_id": 22, "tag_revision": SHA}
    assert (
        product.observe_product(provider, VERSION, 1, True)["publication"] == "verification-failed"
    )
    provider.dispatch.assert_called_once()


def test_failure_is_not_retry_authority(hosted) -> None:
    provider, _plan, row = hosted
    row["conclusion"] = "failure"
    args = approved()
    for _ in range(2):
        assert product.publish_product(args)["publication"] == "publication-failed"
    provider.dispatch.assert_called_once()


def test_tag_appearing_before_dispatch(hosted, monkeypatch: pytest.MonkeyPatch) -> None:
    provider, _plan, _row = hosted
    args = approved()
    monkeypatch.setattr(product, "request", Mock(return_value=[{"ref": "refs/tags/" + TAG}]))
    assert product.publish_product(args)["publication"] == "publication-unresolved"
    provider.dispatch.assert_not_called()


def test_lightweight_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        assets,
        "request",
        Mock(return_value={"ref": "refs/tags/" + TAG, "object": {"type": "commit", "sha": SHA}}),
    )
    assert assets.tag_commit(Mock(), TAG) == SHA


def test_devcore_uses_combined_adapter(hosted) -> None:
    provider, _plan, _row = hosted
    context = product.resolve.return_value
    context.contract_source = product.BUILTIN
    with pytest.raises(ValueError, match="DevCore"):
        product.publish_product(options(["publish-only"]))
    provider.dispatch.assert_not_called()


@pytest.fixture
def failed_publication(hosted):
    provider, _plan, row = hosted
    row["conclusion"] = "failure"
    result = product.publish_product(approved())
    provider.jobs.return_value = [
        {
            "name": "build",
            "status": "completed",
            "run_id": 17,
            "conclusion": "failure",
            "steps": [
                {"name": "Set up job", "status": "completed", "conclusion": "success"},
                {"name": "Authorize publication", "status": "completed", "conclusion": "failure"},
                {"name": "Build", "status": "completed", "conclusion": "skipped"},
            ],
        },
        {
            "name": "publish",
            "status": "completed",
            "run_id": 17,
            "conclusion": "skipped",
        },
    ]
    provider.artifacts.return_value = []
    return provider, row, result


@pytest.mark.parametrize("engine", ["0.12.11", "0.12.12"])
def test_fresh_publication_retry(failed_publication, hosted, engine: str) -> None:
    provider, row, original = failed_publication
    hosted[1]["engine_version"] = engine
    args = options(["publish-only", "--retry-run", "17", "--json"])
    with pytest.raises(ApprovalRequired) as exc:
        product.publish_product(args)
    provider.dispatch.assert_called_once()
    args.approve = exc.value.token
    old_row = dict(row)
    new_row = dict(row, id=18, conclusion="success")

    def dispatch(workflow, branch, inputs):
        new_row["display_title"] = "Forge publication / " + inputs["ticket"]
        return 18

    provider.dispatch.side_effect = dispatch
    provider.run.side_effect = lambda number: old_row if number == 17 else new_row
    result = product.publish_product(args)
    assert result["run_id"] == 18
    assert result["request"] != original["request"]
    assert result["plan"] == dict(original["plan"], engine_version=engine)
    assert result["prior_engine_version"] == "0.12.11"
    assert result["recovery_engine_version"] == engine
    if engine == "0.12.12":
        product.require_historical_local.assert_called_once_with(REPO, SHA, "0.12.11")
    else:
        product.require_historical_local.assert_not_called()
    receipt = latest("product-approval", REPO + "@" + VERSION)
    assert receipt["retry_approval"] == args.approve
    assert receipt["prior_request"] == original["request"]
    assert receipt["retry_run"] == 17
    assert result["publication"] == "publication-verified"
    with product.closing(product.database()) as db:
        attempts = product.SQLiteExecutionStore(db).related(product.publication_key(result["plan"]))
    assert [(correlation, number) for _, correlation, number in attempts] == [
        (original["request"], 17),
        (result["request"], 18),
    ]
    with pytest.raises(ValueError):
        product.publish_product(args)
    assert provider.dispatch.call_count == 2


@pytest.mark.parametrize(
    "conflict", ["artifact", "release", "tag", "publish", "build", "attempt", "active"]
)
def test_reject_unsafe_publication_retry(
    failed_publication, monkeypatch: pytest.MonkeyPatch, conflict: str
) -> None:
    provider, row, _original = failed_publication
    if conflict == "artifact":
        provider.artifacts.return_value = [{"id": 1}]
    elif conflict == "release":
        provider.releases.return_value = [{"tag_name": TAG}]
    elif conflict == "tag":
        monkeypatch.setattr(product, "request", Mock(return_value=[{"ref": TAG}]))
    elif conflict == "publish":
        provider.jobs.return_value[1]["conclusion"] = "success"
    elif conflict == "build":
        provider.jobs.return_value[0]["steps"][-1]["conclusion"] = "success"
    elif conflict == "attempt":
        row["run_attempt"] = 2
    elif conflict == "active":
        row["status"] = "in_progress"
    with pytest.raises(ValueError):
        product.publish_product(options(["publish-only", "--retry-run", "17"]))
    provider.dispatch.assert_called_once()


def test_concurrent_retry_reservation(failed_publication) -> None:
    """Two contenders using the same predecessor cannot both dispatch."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _provider, _row, original = failed_publication
    key = product.replace(product.publication_key(original["plan"]), base_sha="17")
    barrier = Barrier(2)

    def contender():
        with product.closing(product.database()) as db:
            store = product.SQLiteExecutionStore(db)
            barrier.wait(timeout=5)
            return store.reserve(key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(contender)
        second = pool.submit(contender)
        reservations = [first.result(timeout=10), second.result(timeout=10)]
    assert reservations[0][0] == reservations[1][0]
    assert sorted(created for _, created in reservations) == [False, True]


@pytest.mark.parametrize(
    "field,value",
    [
        ("engine_version", "0.12.10"),
        ("engine_version", "0.12.13"),
        ("revision", "f" * 40),
        ("policy_fingerprint", "f" * 64),
        ("contract_digest", "f" * 64),
    ],
)
def test_cross_version_retry_rejects_changed_binding(failed_publication, hosted, field, value):
    provider, _, _ = failed_publication
    plan = hosted[1]
    plan["engine_version"] = "0.12.12"
    plan[field] = value
    with pytest.raises(ValueError):
        product.publish_product(options(["publish-only", "--retry-run", "17"]))
    provider.dispatch.assert_called_once()


@pytest.mark.parametrize("role", ["publication", "certification"])
@pytest.mark.parametrize(
    "failure", ["", "persistent", "wrong-correlation", "wrong-revision", "wrong-tenant"]
)
def test_correlated_observation(
    hosted, monkeypatch: pytest.MonkeyPatch, role: str, failure: str
) -> None:
    provider, plan, row = hosted
    plan[role] = plan["publication"]
    expected = f"Forge {role} / token"
    pending = dict(row, name="Static workflow name", display_title="Static workflow name")
    if failure == "wrong-correlation":
        pending["display_title"] = f"Forge {role} / unrelated"
    if failure == "wrong-revision":
        pending["head_sha"] = "f" * 40
    if failure == "wrong-tenant":
        pending["repository"] = dict(row["repository"], id=99)
    sleep = Mock()
    monkeypatch.setattr(product.time, "sleep", sleep)
    provider.run.side_effect = (
        [pending, dict(row, display_title=expected)] if not failure else [pending] * 4
    )
    if failure:
        with pytest.raises(ValueError, match="mismatch"):
            product.observe_run(provider, plan, 17, "token", role)
        assert provider.run.call_count == (4 if failure == "persistent" else 1)
        assert sleep.call_count == (3 if failure == "persistent" else 0)
    else:
        assert product.observe_run(provider, plan, 17, "token", role)["display_title"] == expected
        assert provider.run.call_count == 2
        sleep.assert_called_once_with(1)
    provider.dispatch.assert_not_called()


def test_generate_product_metadata(hosted, tmp_path: Path) -> None:
    """Preserve platform schema and declaration order without accepting extras."""
    from forge_release.artifact_metadata import generate

    _, plan, _ = hosted
    root = tmp_path / "payload"
    root.mkdir()
    for key, file in FILES.items():
        (root / file).write_bytes(key.encode())
    output = generate(root, plan, 17, "token")
    assert output == generate(root, plan, 17, "token")
    data = json.loads(output[assets.MANIFEST])
    assert data["tag"] == TAG and data["request_id"] == "token"
    assert data["run_id"] == 17 and data["workflow"] == WORKFLOW
    assert assets.checksums(output[assets.CHECKSUMS], set(FILES.values())) == {
        file: digest(key.encode()) for key, file in FILES.items()
    }
    (root / "extra").touch()
    with pytest.raises(ValueError, match="inventory"):
        generate(root, plan, 17, "token")


def test_exclusive_materialization(tmp_path: Path) -> None:
    """Reject aliases and never replace a destination created during download."""
    from forge_release.materialization import install, staging

    target = tmp_path / "saved"
    target.symlink_to(tmp_path / "absent")
    with pytest.raises(FileExistsError), staging(target):
        pytest.fail("accepted a dangling symlink")
    target.unlink()
    with pytest.raises(FileExistsError), staging(target) as stage:
        assert stage is not None
        rows = []
        for filename in ("wheel", assets.CHECKSUMS, assets.MANIFEST):
            (stage / filename).write_bytes(b"x")
            rows.append({"file": filename, "size": 1, "sha256": digest(b"x")})
        target.mkdir()
        verified = {"assets": rows[:1], "checksums": rows[1], "provenance": rows[2]}
        install(stage, target, verified)
    assert target.is_dir() and not list(target.iterdir())
    assert not list(tmp_path.glob(".forge-assets-*"))
    with pytest.raises(SystemExit):
        options(["publish-only", "--materialize", str(target)])


def test_materialization_receipt(hosted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only completed observation records a local receipt, never another dispatch."""
    provider, _, _ = hosted
    product.publish_product(approved())
    target = tmp_path / "saved"
    commit = Mock()
    monkeypatch.setattr(product, "install", commit)
    result = product.observe_product(provider, VERSION, 1, True, destination=target)
    commit.assert_called_once()
    scope = product.publication_scope(REPO, VERSION)
    receipt = latest("product-publication", scope)["materialization"]
    assert result["materialization"] == receipt
    assert receipt["destination"] == str(target) and receipt["run_id"] == 17
    assert receipt["request_id"] == result["request"]
    product.verify_assets.return_value = {"release_id": 21}
    failed = product.observe_product(provider, VERSION, 1, True, destination=target)
    assert failed["state"] == "failed" and "materialization" not in failed
    commit.assert_called_once()
    provider.dispatch.assert_called_once()
