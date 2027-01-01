"""Exercise local release discovery without hosted requests or release mutations."""

import argparse
import json
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_release import console, discovery
from forge_release.contracts import FILENAME, validate
from forge_release.discovery import BUILTIN, resolve, select_profile
from forge_release.operations import ApprovalRequired, approval
from forge_release.preflight import preflight
from forge_release.session import run_session

PRODUCT = "acme/widget"
TARGET = "b" * 40
PROFILE = """
name = "Acme"
provider = "github"
owner = "acme"
distribution = "acme/engine"
[policy]
branch = "main"
qualification = ["engine.yml"]
[repositories.widget]
branch = "main"
qualification = ["quality.yml"]
"""
CONTRACT = """
schema_version = 1
repository = "acme/widget"
version = { path = "pyproject.toml", key = "project.version" }
tag = "widget-v{version}"
source_branches = ["release/{version}", "candidate"]
target = "main"
qualification = ["quality.yml"]
retirement = "keep"

[publication]
workflow = "publish.yml"
inputs = { revision = "expected_sha", request_id = "correlation", version = "release" }

[[artifacts]]
id = "wheel"
file = "widget-{version}-py3-none-any.whl"
verify = ["sha256", "revision"]

[certification]
workflow = "verify.yml"
job = "install"

[recovery]
workflow = "recover.yml"
inputs = { original_run = "publication", request_id = "request", version = "version" }
"""


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


@pytest.fixture
def product(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("FORGE_PROFILE", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "state"))
    profiles = tmp_path / "config/forgemetalware/profiles"
    profiles.mkdir(parents=True)
    (profiles / "acme.toml").write_text(PROFILE)
    root = tmp_path / "checkout"
    root.mkdir()
    git(root, "init", "-q", "-b", "release/2.4.0")
    git(root, "remote", "add", "origin", "git@github.com:acme/widget.git")
    (root / "forge-ci.toml").write_text('schema_version = 1\nlanguage = "python"\n')
    (root / FILENAME).write_text(CONTRACT)
    (root / "pyproject.toml").write_text('[project]\nversion = "2.4.0"\n')
    git(root, "add", ".")
    git(
        root,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=t@example.com",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-qm",
        "product",
    )
    monkeypatch.chdir(root)
    return root


def test_local_contract_is_read_only(
    product: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(discovery, "tool_version", lambda: "0.12.9")
    monkeypatch.setattr(console, "GitHub", Mock(side_effect=AssertionError("no provider")))
    monkeypatch.setattr(console, "record", Mock(side_effect=AssertionError("no writes")))
    git(product, "update-ref", "refs/remotes/origin/main", "HEAD")
    before = {p: p.read_bytes() for p in product.rglob("*") if p.is_file()}
    assert console.console(["contract", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["profile"] == "acme"
    assert result["ecosystem"] == "Acme"
    assert result["distribution"] == "acme/engine"
    assert result["repository"] == PRODUCT
    assert result["engine_version"] == "0.12.9"
    assert result["version"] == "2.4.0"
    assert result["revision"] == result["target_revision"] == git(product, "rev-parse", "HEAD")
    assert result["contract_source"] == FILENAME
    assert result["tag"] == "widget-v2.4.0"
    assert result["target_revision_source"] == "local tracking ref"
    assert result["source_eligible"] and "approval" not in result
    assert len(result["policy_fingerprint"]) == 64
    assert not (product.parent / "state").exists()
    assert before == {p: p.read_bytes() for p in product.rglob("*") if p.is_file()}


def hosted_product(product: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, dict]:
    context = resolve(product)
    provider = Mock(repository=context.repository, base="repos/" + context.repository)
    monkeypatch.setattr(
        "forge_release.preflight.hosted_plan",
        Mock(return_value={"operator": "operator", "branch": {"protected": False}}),
    )
    provider.identity.return_value = {
        "full_name": context.repository,
        "permissions": {"push": True},
        "owner": {"id": 1},
        "id": 2,
        "default_branch": "main",
    }
    provider.branch_revision.side_effect = lambda ref: (
        context.revision if ref == context.source else TARGET
    )
    provider.revision.side_effect = provider.branch_revision
    provider.releases.return_value = []
    provider.runs.return_value = []
    contract = context.contract
    names = [
        *contract["qualification"],
        contract["publication"]["workflow"],
        contract["certification"]["workflow"],
        contract["recovery"]["workflow"],
    ]
    if context.contract_source == BUILTIN:
        names.append("platform-package.yml")
    definitions = {
        name: {
            "jobs": ["check"],
            "definition_sha": "a" * 40,
            "dispatchable": True,
            "triggers": ["workflow_dispatch"],
            "inputs": {},
        }
        for name in names
    }
    roles = ["publication", "recovery"]
    if "inputs" in contract["certification"]:
        roles.append("certification")
    for role in roles:
        spec = contract[role]
        definitions[spec["workflow"]]["inputs"] = {
            key: {
                "type": "boolean"
                if field in {"publish", "hosted_candidate", "certification_only"}
                else "string"
            }
            for field, key in spec["inputs"].items()
        }
    definitions[contract["certification"]["workflow"]]["jobs"] = [contract["certification"]["job"]]
    certification = contract["certification"]
    if "inputs" in certification:
        key = certification["inputs"]["request_id"]
        definitions[certification["workflow"]]["run_name"] = (
            "Forge certification / $" + "{{ inputs." + key + " }}"
        )
    if context.contract_source == BUILTIN:
        definitions["package-release.yml"]["jobs"] += ["package", "publish"]
        definitions["resume-release.yml"]["jobs"] = ["rollout"]
        definitions["platform-package.yml"].update(jobs=["candidate"], triggers=["workflow_call"])
    provider.workflows.return_value = [
        {"path": ".github/workflows/" + name, "state": "active", "id": i}
        for i, name in enumerate(definitions, 1)
    ]
    provider.definition.side_effect = lambda path, sha: definitions[Path(path).name]

    def read(endpoint: str) -> object:
        if "/compare/" in endpoint:
            if endpoint.endswith(f"/{context.revision}...{context.revision}"):
                return {"status": "identical", "ahead_by": 0}
            return {"status": "ahead", "ahead_by": 1}
        if "matching-refs" in endpoint:
            return []
        if endpoint == "user":
            return {"login": "operator"}
        if endpoint.endswith("/FORGE_CI_ACTOR"):
            return {"value": "operator"}
        raise AssertionError(endpoint)

    monkeypatch.setattr("forge_release.preflight.request", read)
    monkeypatch.setattr("forge_release.preflight.verify_pins", Mock(return_value={"sdk": TARGET}))
    monkeypatch.setattr(console, "GitHub", Mock(return_value=provider))
    return provider, definitions


def test_independent_preflight(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = resolve(product)
    provider, _ = hosted_product(product, monkeypatch)
    plan = preflight(provider, context.policy, context.source, context.revision, context=context)
    assert plan["target_revision"] == TARGET
    assert plan["qualification"] == ["quality.yml"]
    assert plan["contract_digest"] == context.contract_digest
    provider.dispatch.assert_not_called()
    provider.integrate.assert_not_called()
    with pytest.raises(ValueError, match="Independent"):
        console.execute(console.options(["release"]))


def test_builtin_devcore(product: Path) -> None:
    git(product, "remote", "set-url", "origin", "https://github.com/markisrt4/forge-devcore.git")
    (product / FILENAME).unlink()
    (product / "repositories.toml").write_text("schema_version = 1\n")
    context = resolve(product)
    assert context.profile_name == "techforge"
    assert context.contract_source == BUILTIN
    assert context.contract["qualification"] == ["self-quality.yml", "native-certification.yml"]
    assert context.contract["publication"]["workflow"] == "package-release.yml"
    assert context.contract["downstream"]["registry"] == "repositories.toml"
    assert context.contract["recovery"]["workflow"] == "resume-release.yml"
    assert context.binding(TARGET)["tag"] == "v2.4.0"
    (product / FILENAME).write_text(CONTRACT)
    with pytest.raises(ValueError, match="cannot override"):
        resolve(product)


def test_native_multiple_artifacts(product: Path) -> None:
    (product / "VERSION").write_text("2.4.0\n")
    data = CONTRACT.replace('path = "pyproject.toml", key = "project.version"', 'path = "VERSION"')
    data = data.replace('id = "wheel"', 'id = "linux"').replace("py3-none-any.whl", "linux.tar.gz")
    (product / FILENAME).write_text(
        data
        + """
[[artifacts]]
id = "android"
file = "widget-{version}-android.zip"
verify = ["revision", "sha256"]
"""
    )
    result = resolve(product).describe()
    assert {item["file"] for item in result["artifacts"]} == {
        "widget-2.4.0-android.zip",
        "widget-2.4.0-linux.tar.gz",
    }


def test_overrides_and_ambiguity(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profiles = product.parent / "config/forgemetalware/profiles"
    (profiles / "second.toml").write_text(PROFILE)
    with pytest.raises(ValueError, match="acme, second.*--profile"):
        resolve(product)
    monkeypatch.setenv("FORGE_PROFILE", "second")
    assert resolve(product).profile_name == "second"
    assert resolve(product, "acme").profile_name == "acme"
    assert resolve(product, "standalone").profile_name == "standalone"
    with pytest.raises(ValueError, match="Unknown ecosystem"):
        resolve(product, "missing")


def test_standalone_never_infers_authority(product: Path) -> None:
    assert select_profile("acme/unregistered")[0] == "standalone"
    assert select_profile("example/unregistered")[0] == "standalone"
    context = resolve(product, "standalone")
    assert context.describe()["distribution"] is None
    with pytest.raises(ValueError, match="hosted"):
        context.binding(TARGET)
    (product / FILENAME).unlink()
    with pytest.raises(ValueError, match=FILENAME):
        resolve(product)


def test_mismatched_identity_and_unsafe_origin(product: Path) -> None:
    with pytest.raises(ValueError, match="differs"):
        resolve(product, expected="acme/engine")
    (product / FILENAME).write_text(CONTRACT.replace(PRODUCT, "acme/other"))
    with pytest.raises(ValueError, match="must match"):
        resolve(product)
    git(product, "remote", "set-url", "origin", "https://github.com.evil.test/acme/widget")
    with pytest.raises(ValueError, match="GitHub"):
        resolve(product)


@pytest.mark.parametrize(
    "field",
    [
        "schema_version",
        "version",
        "qualification",
        "publication",
        "artifacts",
        "certification",
        "recovery",
        "retirement",
        "source_branches",
        "target",
        "tag",
    ],
)
def test_incomplete_contract(product: Path, field: str) -> None:
    data = tomllib.loads(CONTRACT)
    del data[field]
    with pytest.raises(ValueError):
        validate(product, data, PRODUCT)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("schema_version = 1", "schema_version = 2"),
        ("schema_version = 1", "schema_version = true"),
        ("pyproject.toml", "../pyproject.toml"),
        ("pyproject.toml", "/tmp/pyproject.toml"),
        ("publish.yml", "../publish.yml"),
        ("quality.yml", "publish.yml"),
        ("verify.yml", "publish.yml"),
        ("sha256", "none"),
        ("correlation", "expected_sha"),
        ("widget-v{version}", "latest"),
        ('"main"', '"../main"'),
        ('"keep"', '"automatic"'),
        ("schema_version = 1", "schema_version = 1\nskip_approval = true"),
    ],
)
def test_invalid_contract(product: Path, old: str, new: str) -> None:
    with pytest.raises(ValueError):
        validate(product, tomllib.loads(CONTRACT.replace(old, new)), PRODUCT)


def test_unsafe_metadata_and_artifact_collisions(product: Path) -> None:
    (product / "link.toml").symlink_to("pyproject.toml")
    with pytest.raises(ValueError, match="symlink"):
        validate(product, tomllib.loads(CONTRACT.replace("pyproject.toml", "link.toml")), PRODUCT)
    for identity, filename in [("WHEEL", "other.zip"), ("other", "widget-2.4.0-py3-none-any.whl")]:
        data = tomllib.loads(CONTRACT)
        data["artifacts"].append(
            {"id": identity, "file": filename, "verify": ["sha256", "revision"]}
        )
        with pytest.raises(ValueError, match="Ambiguous"):
            validate(product, data, PRODUCT)


def test_contract_and_target_bound_to_approval(product: Path) -> None:
    context = resolve(product)
    args = argparse.Namespace(action="release", repository=PRODUCT, approve=None)
    with pytest.raises(ApprovalRequired) as challenge:
        approval(args, context.binding(TARGET))
    args.approve = challenge.value.token
    path = product / FILENAME
    path.write_text(
        "# comment\n" + CONTRACT.replace('"sha256", "revision"', '"revision", "sha256"')
    )
    equivalent = resolve(product)
    assert equivalent.policy_fingerprint == context.policy_fingerprint
    assert approval(args, equivalent.binding(TARGET)) == args.approve
    with pytest.raises(ApprovalRequired):
        approval(args, context.binding("d" * 40))
    path.write_text(CONTRACT.replace("publish.yml", "second.yml"))
    changed = resolve(product)
    assert changed.contract_digest != context.contract_digest
    with pytest.raises(ApprovalRequired):
        approval(args, changed.binding(TARGET))
    with pytest.raises(ValueError, match="committed"):
        context.recheck(product)


def test_profile_minimum_and_branch_eligibility(product: Path) -> None:
    path = product / FILENAME
    path.write_text(CONTRACT.replace("quality.yml", "weaker.yml"))
    with pytest.raises(ValueError, match="mandatory"):
        resolve(product).binding(TARGET)
    path.write_text(CONTRACT.replace("release/{version}", "stable"))
    with pytest.raises(ValueError, match="eligible"):
        resolve(product).binding(TARGET)


def test_changed_profile_invalidates_approval(product: Path) -> None:
    context = resolve(product)
    args = argparse.Namespace(action="release", repository=PRODUCT, approve=None)
    with pytest.raises(ApprovalRequired) as challenge:
        approval(args, context.binding(TARGET))
    args.approve = challenge.value.token
    profile_path = product.parent / "config/forgemetalware/profiles/acme.toml"
    profile_path.write_text(PROFILE.replace("acme/engine", "acme/new-engine"))
    changed = resolve(product)
    assert context.contract_digest == changed.contract_digest
    assert context.policy_fingerprint != changed.policy_fingerprint
    with pytest.raises(ApprovalRequired):
        approval(args, changed.binding(TARGET))
    with pytest.raises(ValueError, match="changed"):
        context.recheck(product)


def test_contract_errors_leave_no_state(product: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (product / FILENAME).write_text("schema_version = 9000\n")
    assert console.console(["contract", "--repository", PRODUCT, "--json"]) == 2
    assert "schema_version" in json.loads(capsys.readouterr().out)["error"]
    assert not (product.parent / "state").exists()


def test_optional_downstream(product: Path) -> None:
    (product / "consumers.toml").write_text("schema_version = 1\n")
    (product / FILENAME).write_text(
        CONTRACT
        + """
[downstream]
registry = "consumers.toml"
job = "update-pins"
"""
    )
    context = resolve(product)
    assert context.describe()["downstream"]["job"] == "update-pins"
    with pytest.raises(ValueError, match="committed"):
        context.verify_files(product)


def test_retirement_cannot_target_integration_branch(product: Path) -> None:
    data = tomllib.loads(CONTRACT)
    data.update(retirement="after-certification", source_branches=["main"])
    with pytest.raises(ValueError, match="cannot be retired"):
        validate(product, data, PRODUCT)


def commit_product(product: Path) -> None:
    git(product, "add", ".")
    git(
        product,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=t@example.com",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-qm",
        "candidate",
    )


@pytest.mark.parametrize(
    "language,expected",
    [("python", ["python"]), ("cpp", ["native"]), ("mixed", ["native", "python"])],
)
def test_plan_language_and_target(
    product: Path, monkeypatch: pytest.MonkeyPatch, language: str, expected: list[str]
) -> None:
    policy = product.parent / "config/forgemetalware/profiles/acme.toml"
    policy.write_text(PROFILE.replace('"main"', '"stable"'))
    contract = CONTRACT.replace('target = "main"', 'target = "stable"')
    if language != "python":
        contract = (
            contract.replace('path = "pyproject.toml", key = "project.version"', 'path = "VERSION"')
            .replace('id = "wheel"', 'id = "sdk"')
            .replace("py3-none-any.whl", "linux.tar.gz")
        )
        (product / "pyproject.toml").unlink()
        (product / "VERSION").write_text("2.4.0\n")
    (product / FILENAME).write_text(contract)
    (product / "forge-ci.toml").write_text(f'schema_version = 1\nlanguage = "{language}"\n')
    commit_product(product)
    provider, _ = hosted_product(product, monkeypatch)
    plan = console.execute(console.options(["preflight"]))
    assert plan["local_adapters"] == expected and plan["target"] == "stable"
    assert plan["state"] == "planning-only" and not plan["execution_supported"]
    assert plan["qualification"]["hosted"] == [{"workflow": "quality.yml", "state": "required"}]
    assert plan["artifacts"][0]["id"] == ("wheel" if language == "python" else "sdk")
    assert not (product.parent / "state").exists()
    assert not git(product, "status", "--porcelain")
    for action in ("prepare-release", "release"):
        with pytest.raises(ValueError, match="Independent"):
            console.execute(console.options([action]))
    provider.dispatch.assert_not_called()
    provider.integrate.assert_not_called()


@pytest.mark.parametrize("plain", [True, False])
def test_contract_preparation(product: Path, monkeypatch: pytest.MonkeyPatch, plain: bool) -> None:
    if plain:
        (product / FILENAME).write_text(
            CONTRACT.replace('path = "pyproject.toml", key = "project.version"', 'path = "VERSION"')
        )
        (product / "VERSION").write_bytes(b"2.4.0\r\n")
        (product / "pyproject.toml").unlink()
    else:
        (product / "pyproject.toml").write_text(
            "[other]\nversion='2.4.0'\n[project]\nversion='2.4.0' # keep\n"
        )
    (product / "forge_ci").mkdir()
    manifest = product / "forge_ci/consumer-manifest.json"
    manifest.write_text("unrelated")
    commit_product(product)
    monkeypatch.setattr("forge_release.ancestry.reconcile", Mock(return_value=TARGET))
    remote = Mock(return_value=f"{TARGET}\trefs/heads/main")
    monkeypatch.setattr("forge_release.candidate_prepare.remote_candidate", remote)
    args = console.options(
        ["prepare-candidate", "--bump", "patch", "--candidate-branch", "candidate"]
    )
    with pytest.raises(ApprovalRequired) as challenge:
        console.execute(args)
    args.approve = challenge.value.token
    plan = console.execute(args)
    assert plan["tag"] == "widget-v2.4.1" and remote.call_args.args[2] == ("widget-v2.4.1",)
    assert git(product, "branch", "--show-current") == "candidate"
    assert manifest.read_text() == "unrelated"
    if plain:
        assert (product / "VERSION").read_bytes() == b"2.4.1\r\n"
    else:
        assert (
            product / "pyproject.toml"
        ).read_text() == "[other]\nversion='2.4.0'\n[project]\nversion='2.4.1' # keep\n"


def test_reuse_product_gates(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (product / FILENAME).write_text(
        CONTRACT.replace('["quality.yml"]', '["quality.yml","native.yml","extra.yml"]')
    )
    commit_product(product)
    provider, _ = hosted_product(product, monkeypatch)
    context = resolve(product)
    run = {
        "id": 4,
        "head_sha": context.revision,
        "head_branch": context.source,
        "repository": {"full_name": PRODUCT},
        "head_repository": {"full_name": PRODUCT},
        "event": "push",
        "path": ".github/workflows/quality.yml",
        "conclusion": "success",
        "status": "completed",
    }
    provider.run.return_value = run
    provider.runs.side_effect = [
        [dict(run, head_sha=TARGET), run],
        [dict(run, id=5, path=".github/workflows/native.yml", status="queued", conclusion=None)],
        [],
    ]
    monkeypatch.setattr("forge_release.qualification.require_local", Mock(return_value={}))
    plan = console.execute(console.options(["preflight"]))
    assert plan["qualification"]["local"] == "verified"
    assert [s["state"] for s in plan["qualification"]["hosted"]] == [
        "verified",
        "running",
        "required",
    ]
    provider.run.assert_called_once_with(4)
    provider.dispatch.assert_not_called()


def devcore_checkout(product: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, dict]:
    git(product, "remote", "set-url", "origin", "https://github.com/markisrt4/forge-devcore.git")
    (product / FILENAME).unlink()
    (product / "repositories.toml").write_text(
        'schema_version = 1\n[repositories.sdk]\nrelease = {branch="main", pins="installer"}\n'
    )
    commit_product(product)
    return hosted_product(product, monkeypatch)


@pytest.mark.parametrize(
    "failure",
    ["inactive", "mapping", "dispatch", "required", "certification", "recovery", "release", "tag"],
)
def test_readiness_blocks_integration(
    product: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    provider, definitions = devcore_checkout(product, monkeypatch)
    package = definitions["package-release.yml"]
    if failure == "inactive":
        for row in provider.workflows.return_value:
            if row["path"].endswith("/package-release.yml"):
                row["state"] = "disabled_manually"
    elif failure == "mapping":
        package["inputs"]["expected_sha"]["type"] = "boolean"
    elif failure == "dispatch":
        package["dispatchable"] = False
    elif failure == "required":
        package["inputs"]["other"] = {"required": "true"}
    elif failure == "certification":
        package["jobs"].remove("certify")
    elif failure == "recovery":
        definitions["resume-release.yml"]["inputs"].pop("request_id")
    elif failure == "release":
        provider.releases.return_value = [{"tag_name": "v2.4.0", "draft": True}]
    else:
        monkeypatch.setattr(
            "forge_release.preflight.request",
            Mock(side_effect=[{"status": "ahead"}, [{"ref": "refs/tags/v2.4.0"}]]),
        )
    with pytest.raises(ValueError) as error:
        console.execute(console.options(["prepare-release"]))
    assert not isinstance(error.value, ApprovalRequired)
    provider.integrate.assert_not_called()
    provider.dispatch.assert_not_called()


@pytest.mark.parametrize("change", ["profile", "source", "target", "definition", "contract"])
def test_approved_material_changes(
    product: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from forge_release.preflight import revalidate

    provider, definitions = devcore_checkout(product, monkeypatch)
    context = resolve(product)
    plan = preflight(provider, context.policy, context.source, context.revision, context=context)
    assert plan["execution_supported"] and plan["consumer_revisions"] == {"sdk": TARGET}
    args = console.options(["release", "--repository", context.repository])
    with pytest.raises(ApprovalRequired) as challenge:
        approval(args, plan)
    args.approve = challenge.value.token
    if change == "profile":
        monkeypatch.setenv("FORGE_PROFILE", "standalone")
    elif change == "contract":
        (product / FILENAME).write_text(CONTRACT)
    elif change == "definition":
        definitions["package-release.yml"]["definition_sha"] = "e" * 40
    else:
        provider.branch_revision.side_effect = (
            ["e" * 40, TARGET] if change == "source" else [context.revision, "e" * 40]
        )
    with pytest.raises(ValueError):
        revalidate(provider, context, plan)
    provider.integrate.assert_not_called()
    provider.dispatch.assert_not_called()


def test_planned_dispatch_retains_reservation(
    product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forge_release.operations import submit_workflow

    provider, definitions = devcore_checkout(product, monkeypatch)
    context = resolve(product)
    plan = preflight(provider, context.policy, context.source, context.revision, context=context)
    workflow = "self-quality.yml"
    receipt = plan["workflows"][workflow]
    args = console.options(
        [
            "dispatch",
            "--repository",
            context.repository,
            "--branch",
            context.source,
            "--revision",
            context.revision,
            "--workflow",
            workflow,
        ]
    )
    provider.dispatch.return_value = 53
    with pytest.raises(ApprovalRequired) as challenge:
        submit_workflow(provider, args, approved_workflow=receipt)
    args.approve = challenge.value.token
    for _ in range(2):
        assert submit_workflow(provider, args, approved_workflow=receipt)["run_id"] == 53
    definitions[workflow]["definition_sha"] = "e" * 40
    with pytest.raises(ValueError, match="changed"):
        submit_workflow(provider, args, approved_workflow=receipt)
    provider.dispatch.assert_called_once()


def test_candidate_requires_eligible_destination(
    product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = Mock(side_effect=AssertionError("remote access"))
    monkeypatch.setattr("forge_release.candidate_prepare.remote_candidate", remote)
    for extra in ([], ["--candidate-branch", "main"], ["--candidate-branch", "invalid"]):
        with pytest.raises(ValueError, match="eligible"):
            console.execute(console.options(["prepare-candidate", "--bump", "minor", *extra]))
    remote.assert_not_called()
    assert not git(product, "status", "--porcelain")


def test_devcore_exact_transition(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the approved transition can reach the existing publication adapter."""
    provider, _ = devcore_checkout(product, monkeypatch)
    context = resolve(product)
    heads = {context.source: context.revision, "main": TARGET}
    provider.branch_revision.side_effect = heads.__getitem__
    provider.integrate.side_effect = heads.__setitem__
    stages = [
        {"workflow": name, "state": "verified", "run_id": number}
        for number, name in enumerate(context.contract["qualification"], 1)
    ]
    monkeypatch.setattr(
        "forge_release.orchestrate.qualification_plan",
        Mock(return_value={"local": "verified", "hosted": stages}),
    )
    monkeypatch.setattr("forge_release.orchestrate.require_local", Mock())
    monkeypatch.setattr("forge_release.orchestrate.gate", Mock())
    publish = Mock(return_value={"state": "verified"})
    monkeypatch.setattr("forge_release.publication.publish_hosted", publish)
    args = console.options(["release", "--json"])
    with pytest.raises(ApprovalRequired) as challenge:
        run_session(args, console.execute)
    provider.integrate.assert_not_called()
    args.approve = challenge.value.token
    result = run_session(args, console.execute)
    assert result["qualification_runs"] == [1, 2]
    provider.integrate.assert_called_once_with("main", context.revision)
    provider.dispatch.assert_not_called()
    publish.assert_called_once()
    assert publish.call_args.kwargs["approved_workflow"]["definition_sha"] == "a" * 40


CERTIFICATION_MAPPING = {
    "revision": "expected_sha",
    "version": "version",
    "publication_run": "publication_run_id",
    "release_id": "release_id",
    "provenance_sha256": "provenance_sha256",
    "request_id": "correlation",
}


def certification_contract() -> str:
    mapping = ", ".join(f'{key} = "{value}"' for key, value in CERTIFICATION_MAPPING.items())
    return CONTRACT.replace(
        'job = "install"',
        'job = "install"\ninputs = { ' + mapping + " }",
    )


def test_independent_certification_contract(product: Path) -> None:
    data = tomllib.loads(certification_contract())
    assert validate(product, data, PRODUCT) == "2.4.0"
    assert data["certification"]["inputs"] == CERTIFICATION_MAPPING


@pytest.mark.parametrize("role", sorted(CERTIFICATION_MAPPING))
def test_missing_certification_input(product: Path, role: str) -> None:
    data = tomllib.loads(certification_contract())
    del data["certification"]["inputs"][role]
    with pytest.raises(ValueError, match="certification.inputs"):
        validate(product, data, PRODUCT)


def test_unknown_certification_input(product: Path) -> None:
    data = tomllib.loads(certification_contract())
    data["certification"]["inputs"]["unknown"] = "unknown"
    with pytest.raises(ValueError, match="unsupported"):
        validate(product, data, PRODUCT)


def test_duplicate_certification_input(product: Path) -> None:
    data = tomllib.loads(certification_contract())
    data["certification"]["inputs"]["version"] = "EXPECTED_SHA"
    with pytest.raises(ValueError, match="Ambiguous certification"):
        validate(product, data, PRODUCT)


@pytest.fixture
def certification_product(product: Path) -> Path:
    (product / FILENAME).write_text(certification_contract())
    commit_product(product)
    return product


def test_certification_workflow_readiness(
    certification_product: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from forge_release.readiness import workflow_plan

    context = resolve(certification_product)
    provider, _ = hosted_product(certification_product, monkeypatch)
    receipts = workflow_plan(provider, context, "main", TARGET)

    assert receipts["verify.yml"]["correlated"] is True
    assert receipts["verify.yml"]["dispatchable"] is True
    assert receipts["verify.yml"]["definition_sha"] == "a" * 40

    provider.dispatch.assert_not_called()
    provider.integrate.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [
        "dispatch",
        "correlation",
        "job",
        "missing-input",
        "input-type",
        "required-unmapped",
        "default-registration",
    ],
)
def test_certification_workflow_rejected(
    certification_product: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    from forge_release.readiness import workflow_plan

    context = resolve(certification_product)
    provider, definitions = hosted_product(certification_product, monkeypatch)
    definition = definitions["verify.yml"]

    if failure == "dispatch":
        definition["dispatchable"] = False
    elif failure == "correlation":
        definition["run_name"] = "Uncorrelated certification"
    elif failure == "job":
        definition["jobs"] = ["unrelated"]
    elif failure == "missing-input":
        del definition["inputs"]["provenance_sha256"]
    elif failure == "input-type":
        definition["inputs"]["expected_sha"]["type"] = "boolean"
    elif failure == "required-unmapped":
        definition["inputs"]["unmapped"] = {
            "type": "string",
            "required": True,
        }
    elif failure == "default-registration":

        def read_definition(path: str, sha: str) -> dict:
            result = definitions[Path(path).name]
            if path.endswith("/verify.yml") and sha == TARGET:
                return {**result, "dispatchable": False}
            return result

        provider.definition.side_effect = read_definition

    with pytest.raises(ValueError):
        workflow_plan(provider, context, "main", TARGET)

    provider.dispatch.assert_not_called()
    provider.integrate.assert_not_called()


def test_certification_policy_invalidates_approval(
    certification_product: Path,
) -> None:
    context = resolve(certification_product)
    args = argparse.Namespace(action="release", repository=PRODUCT, approve=None)

    with pytest.raises(ApprovalRequired) as challenge:
        approval(args, context.binding(TARGET))

    args.approve = challenge.value.token
    assert approval(args, context.binding(TARGET)) == args.approve

    path = certification_product / FILENAME
    path.write_text(certification_contract().replace('job = "install"', 'job = "certify"'))
    changed = resolve(certification_product)

    assert changed.contract_digest != context.contract_digest
    with pytest.raises(ApprovalRequired):
        approval(args, changed.binding(TARGET))


def test_legacy_certification_contract(product: Path) -> None:
    context = resolve(product)
    assert "inputs" not in context.contract["certification"]
    assert context.contract["certification"]["job"] == "install"


@pytest.mark.parametrize("mapped", [False, True])
def test_certification_preflight_capability(
    product: Path, monkeypatch: pytest.MonkeyPatch, mapped: bool
) -> None:
    if mapped:
        (product / FILENAME).write_text(certification_contract())
        commit_product(product)
    context = resolve(product)
    provider, _ = hosted_product(product, monkeypatch)
    plan = preflight(provider, context.policy, context.source, context.revision, context=context)
    assert plan["certification_ready"] is mapped
    assert not plan["execution_supported"]
    assert {"step": "independent certification", "supported": False} in plan["steps"]
    provider.dispatch.assert_not_called()
    provider.integrate.assert_not_called()


@pytest.mark.parametrize(
    ("language", "interruption"),
    [
        ("python", "none"),
        ("python", "lost"),
        ("python", "failed"),
        ("python", "drift"),
        ("python", "blocked"),
        ("cpp", "none"),
        ("mixed", "lost"),
    ],
)
def test_independent_lifecycle(
    product: Path, monkeypatch: pytest.MonkeyPatch, language: str, interruption: str
) -> None:
    """Use the real orchestrator and SQLite reservations with a simulated host."""
    contract = certification_contract()
    if language == "cpp":
        contract = contract.replace('id = "wheel"', 'id = "sdk"').replace(
            "py3-none-any.whl", "sdk.tar.gz"
        )
    elif language == "mixed":
        contract += (
            '\n[[artifacts]]\nid = "sdk"\nfile = "widget-{version}-sdk.tar.gz"\n'
            'verify = ["sha256", "revision"]\n'
        )
    (product / FILENAME).write_text(contract)
    (product / "forge-ci.toml").write_text(f'schema_version = 1\nlanguage = "{language}"\n')
    commit_product(product)
    provider, definitions = hosted_product(product, monkeypatch)
    definitions["publish.yml"]["run_name"] = "Forge publication / $" + "{{ inputs.correlation }}"
    context = resolve(product)
    heads = {context.source: context.revision, "main": TARGET}
    provider.branch_revision.side_effect = heads.__getitem__

    def integrate(branch, before, after):
        assert heads[branch] == before
        heads[branch] = after

    provider.guarded_ref.side_effect = integrate
    provider.jobs.return_value = [
        {
            "run_id": 13,
            "name": "install",
            "status": "completed",
            "conclusion": "failure" if interruption == "failed" else "success",
        }
    ]
    repo = provider.identity.return_value
    runs = {}

    def dispatch(workflow, branch, inputs):
        publishing = workflow == "publish.yml"
        number = 12 if publishing else 13
        role = "publication" if publishing else "certification"
        path = ".github/workflows/" + workflow
        workflow_id = next(w["id"] for w in provider.workflows.return_value if w["path"] == path)
        runs[number] = {
            "repository": repo,
            "head_repository": repo,
            "id": number,
            "workflow_id": workflow_id,
            "path": path,
            "head_branch": branch,
            "head_sha": context.revision,
            "event": "workflow_dispatch",
            "run_attempt": 1,
            "status": "completed",
            "conclusion": "success",
            "display_title": f"Forge {role} / " + inputs["correlation"],
        }
        if not publishing:
            assert inputs["publication_run_id"] == "12"
            assert inputs["provenance_sha256"] == "e" * 64
            if interruption == "lost":
                raise OSError("uncertain dispatch")
        return number

    provider.run.side_effect = runs.__getitem__
    provider.dispatch.side_effect = dispatch
    monkeypatch.setattr("forge_release.product_publication.GitHub", Mock(return_value=provider))
    monkeypatch.setattr("forge_release.product_publication.request", Mock(return_value=[]))
    verified = {
        "release_id": 44,
        "assets": context.describe()["artifacts"],
        "provenance": {"sha256": "e" * 64},
    }
    for module in ("product_publication", "product_certification"):
        monkeypatch.setattr(f"forge_release.{module}.verify_assets", Mock(return_value=verified))
    for module in ("orchestrate", "product_publication"):
        monkeypatch.setattr(f"forge_release.{module}.require_local", Mock())
        monkeypatch.setattr(f"forge_release.{module}.gate", Mock())
        monkeypatch.setattr(
            f"forge_release.{module}.qualification_plan",
            Mock(
                return_value={
                    "local": "verified",
                    "hosted": [{"workflow": "quality.yml", "run_id": 7, "state": "verified"}],
                }
            ),
        )
    args = console.options(["release", "--json"])
    with pytest.raises(ApprovalRequired) as challenge:
        run_session(args, console.execute)
    args.approve = challenge.value.token
    if interruption == "drift":
        heads["main"] = "d" * 40
        with pytest.raises(ApprovalRequired):
            run_session(args, console.execute)
        provider.guarded_ref.assert_not_called()
        return
    if interruption == "blocked":
        from forge_release.milestones import history

        provider.guarded_ref.side_effect = ValueError("Refusing rewritten push destination")
        with pytest.raises(ValueError, match="rewritten push destination"):
            run_session(args, console.execute)
        assert heads["main"] == TARGET
        assert history("qualification", context.describe())["runs"] == [7]
        assert not history("integration", context.describe())
        provider.dispatch.assert_not_called()
        provider.guarded_ref.assert_called_once_with("main", TARGET, context.revision)
        provider.guarded_ref.reset_mock()
        provider.guarded_ref.side_effect = integrate
    report = run_session(args, console.execute)
    if interruption == "lost":
        assert report["certification"] == "unresolved"
        provider.runs.return_value = [runs[13]]
    report = run_session(console.options(["release", "--json"]), console.execute)
    assert report["session"]["state"] == report["state"]
    expected = "failed" if interruption == "failed" else "verified"
    assert report["certification"] == expected
    recovery = console.options(
        ["resume-certification", "--version", context.version, "--run", "12", "--json"]
    )
    assert console.execute(recovery)["certification"] == expected
    recovery.retry_run = 13
    with pytest.raises(ValueError, match="Product recovery"):
        console.execute(recovery)
    provider.guarded_ref.assert_called_once_with("main", TARGET, context.revision)
    assert provider.dispatch.call_count == 2


def test_terminal_reopen_and_refresh(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new checkout cannot renew or erase a signed historical gate."""
    from forge_release.evidence import record
    from forge_release.milestones import save_phase
    from forge_release.terminal_state import snapshot

    provider, _ = hosted_product(product, monkeypatch)
    context = resolve(product)
    plan = dict(context.describe(), repository_id=2, owner_id=1)
    save_phase("qualification", plan, runs=[1])
    save_phase("integration", plan, runs=[1])
    save_phase(
        "certification", plan, state="verified", binding={"release_id": 5, "assets": [1]}, run_id=9
    )
    record(
        "product-verified",
        PRODUCT + "@2.4.0",
        {"tag_revision": context.revision, "release_id": 5, "assets": [1]},
    )
    releases = [{"tag_name": plan["tag"], "id": 5, "published_at": "today"}]
    monkeypatch.setattr(
        "forge_release.terminal_state.tag_commit", Mock(return_value=context.revision)
    )
    monkeypatch.setattr(
        "forge_release.terminal_state.request", Mock(return_value={"status": "ahead"})
    )
    provider.branch_revision.return_value = context.revision
    provider.branch_revision.side_effect = None
    (product / "README").write_text("subsequent checkout")
    commit_product(product)
    for _ in range(2):
        view = snapshot(resolve(product), provider, releases)
        assert view["completed"] and view["action"] == "Release complete"
        assert view["checkout qualification"] == "REQUIRED"
        assert view["historical qualification"].endswith(context.revision[:12])
        assert view["integration"] == "VERIFIED"
    releases[0]["id"] = 6
    assert not snapshot(resolve(product), provider, releases)["completed"]
    provider.dispatch.assert_not_called()


def test_guided_profile(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = console.options(
        ["configure-profile", "--profile", "other", "--distribution", "acme/devcore", "--json"]
    )
    with pytest.raises(ApprovalRequired) as challenge:
        console.execute(args)
    args.approve = challenge.value.token
    assert console.execute(args)["state"] == "configured"
    with pytest.raises(ValueError, match="unused"):
        console.execute(args)
    with pytest.raises(ValueError, match="Ambiguous"):
        resolve(product)
    monkeypatch.setattr("builtins.input", lambda _: "2")
    assert select_profile(PRODUCT, interactive=True)[0] == "other"
    monkeypatch.setenv("FORGE_PROFILE", "acme")
    assert select_profile(PRODUCT, interactive=True)[0] == "acme"
    assert select_profile(PRODUCT, "other", interactive=True)[0] == "other"
    assert not git(product, "status", "--porcelain")


def test_hosted_artifact_boundaries(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use a real product contract without ever publishing or running the payload."""
    from forge_release import hosted_artifacts as hosted

    (product / FILENAME).write_text(certification_contract())
    commit_product(product)
    sha = git(product, "rev-parse", "HEAD")
    provider = Mock(repository=PRODUCT, base="repos/" + PRODUCT)
    provider.branch_revision.return_value = sha
    identity = {"id": 5, "owner": {"id": 6}, "full_name": PRODUCT}
    provider.run.return_value = {
        "id": 42,
        "event": "workflow_dispatch",
        "path": ".github/workflows/publish.yml",
        "head_branch": "main",
        "head_sha": sha,
        "run_attempt": 1,
        "display_title": "Forge publication / token",
        "repository": identity,
        "head_repository": identity,
    }
    env = {
        "GITHUB_SHA": sha,
        "EXPECTED_SHA": sha,
        "RELEASE_ACTOR": "operator",
        "GITHUB_ACTOR": "operator",
        "GITHUB_TRIGGERING_ACTOR": "operator",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_RUN_ID": "42",
        "GITHUB_REPOSITORY_ID": "5",
        "GITHUB_REPOSITORY_OWNER_ID": "6",
        "VERSION": "2.4.0",
        "REQUEST_ID": "token",
    }
    plan = hosted.authorize(provider, product, "publication", env)
    for key in ("GITHUB_TRIGGERING_ACTOR", "GITHUB_RUN_ATTEMPT", "EXPECTED_SHA", "VERSION"):
        with pytest.raises(ValueError):
            hosted.authorize(provider, product, "publication", dict(env, **{key: "wrong"}))
    payload = product / "payload"
    payload.mkdir()
    wheel = payload / plan["artifacts"][0]["file"]
    wheel.write_bytes(b"opaque")
    provider.releases.return_value = [{"tag_name": plan["tag"]}]
    monkeypatch.setattr(hosted, "request", Mock(return_value=[]))
    with pytest.raises(ValueError, match="Existing release"):
        hosted.prepare(provider, plan, payload, 42, "token")
    provider.releases.return_value = []
    hosted.prepare(provider, plan, payload, 42, "token")
    wheel.write_bytes(b"changed")
    send = Mock(side_effect=AssertionError("unexpected write"))
    monkeypatch.setattr(hosted.subprocess, "run", send)
    with pytest.raises(ValueError, match="metadata changed"):
        hosted.publish(provider, plan, payload, 42, "token")
    send.assert_not_called()


@pytest.mark.parametrize("accept", [False, True])
def test_dashboard_enrollment(
    certification_product: Path, monkeypatch: pytest.MonkeyPatch, accept: bool
) -> None:
    from forge_release import profile_setup, session

    product = certification_product
    monkeypatch.setattr(session, "interactive", lambda _: True)
    monkeypatch.setattr(session.ReleaseStatus, "create", Mock(return_value=None))

    directory = product.parent / "config/forgemetalware/profiles"
    existing = directory / "acme.toml"
    existing.write_text(PROFILE.split("[repositories.widget]")[0])
    original = existing.read_bytes()
    monkeypatch.setattr(profile_setup, "interactive", lambda args: not args.approve)
    answers = iter(["", "", "y" if accept else "n"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    args = console.options(["dashboard"])

    def execute(request):
        assert request.profile == "widget" and request.repository == PRODUCT
        approval(request, {"revision": request.revision, "version": request.version})
        return {"state": "verified"}

    release_review = Mock(return_value="y")
    result = run_session(args, execute, release_review)
    assert (result is not None) is accept
    assert release_review.call_count == int(accept)
    assert args.approve is None and existing.read_bytes() == original
    assert (directory / "widget.toml").exists() is accept
    if accept:
        assert args.repository == PRODUCT and args.profile == "widget"
        context = resolve(product, args.profile, args.repository)
        context.require_enrollment()
        assert context.policy["distribution"] == "acme/engine"


def test_dashboard_selects_compatible_profile_only_after_review(
    product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forge_release import profile_setup

    monkeypatch.setattr(profile_setup, "interactive", lambda _: True)
    monkeypatch.setattr("builtins.input", lambda _: "acme")
    args = console.options(["dashboard", "--profile", "standalone"])
    assert profile_setup.dashboard_profile(args, product)
    assert args.profile == "acme" and args.approve is None


def test_interrupted_release_session(
    certification_product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exact interactive approvals survive interruption, never policy or plan drift."""
    from forge_release import session

    monkeypatch.setattr(session, "interactive", lambda args: not args.json)
    monkeypatch.setattr(session, "dashboard_profile", lambda *a: True)
    args = console.options(["release", "--version", "2.4.0"])
    plan = {"revision": resolve(certification_product).revision, "target_revision": TARGET}
    prompt = Mock(return_value="y")
    interrupted = True

    def release(request):
        approval(request, plan)
        if interrupted:
            raise KeyboardInterrupt
        return {"state": "verified"}

    with pytest.raises(KeyboardInterrupt):
        session.run_session(args, release, prompt)
    prompt.assert_called_once()
    with pytest.raises(ApprovalRequired):
        session.run_session(console.options(["release", "--json"]), release, prompt)
    interrupted = False
    assert session.run_session(args, release, prompt)["state"] == "verified"
    prompt.assert_called_once()
    interrupted = True
    with pytest.raises(KeyboardInterrupt):
        session.run_session(args, release, prompt)
    plan["target_revision"] = "d" * 40
    prompt.return_value = "n"
    assert session.run_session(args, release, prompt) is None
    assert prompt.call_count == 3


def test_successive_session_decisions(
    certification_product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forge_release import session
    from forge_release.hosted_readiness import PrerequisiteError

    monkeypatch.setattr(session, "interactive", lambda _: True)
    monkeypatch.setattr(session, "dashboard_profile", lambda *a: True)
    args = console.options(["dashboard"])
    prompt = Mock(return_value="y")
    decisions = [
        PrerequisiteError("Workflow", "missing", "Register workflow"),
        ApprovalRequired("first", "token-one"),
        ApprovalRequired("second", "token-two"),
    ]
    for exc in decisions[1:]:
        exc.plan = str(exc)
    execute = Mock(side_effect=[*decisions, {"state": "verified"}])
    assert session.run_session(args, execute, prompt)["state"] == "verified"
    assert prompt.call_count == 3
    assert "token-" not in str(prompt.call_args_list)
    assert args.approve is None


def test_session_recovers_certification_once(
    product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forge_release import session

    devcore_checkout(product, monkeypatch)
    monkeypatch.setattr(session, "interactive", lambda _: True)
    monkeypatch.setattr(session, "dashboard_profile", lambda *a: True)
    prompt = Mock(return_value="y")

    def execute(request):
        if request.action == "release":
            return dict(state="failed", publish="verified", certify="unverified", run_id=41)
        assert request.run == [41] and not request.workflow
        request.workflow = "resume-release.yml"
        approval(
            request,
            dict(
                workflow=request.workflow,
                revision=TARGET,
                definition="abc",
                retry=request.retry_run,
            ),
        )
        return dict(state="failed", certification="failed", run_id=42)

    result = session.run_session(console.options(["release"]), execute, prompt)
    assert result["run_id"] == 42
    assert prompt.call_count == 2


def test_session_profile_uses_bound_policy(
    certification_product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forge_release.evidence import record
    from forge_release.profile_setup import session_profile

    root = certification_product
    context = resolve(root)
    directory = root.parent / "config/forgemetalware/profiles"
    (directory / "alternative.toml").write_text(PROFILE.replace("acme/engine", "acme/alternate"))
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("unexpected prompt")))
    record("release-session", f"{PRODUCT}@2.4.0", {"binding": context.describe()})
    assert session_profile(root, PRODUCT) == "acme"
    (directory / "acme.toml").write_text(PROFILE.replace("acme/engine", "acme/changed"))
    with pytest.raises(ValueError, match="authenticated release identity"):
        session_profile(root, PRODUCT)


def test_resume_gate_outside_recent_history(
    certification_product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forge_release.milestones import save_phase
    from forge_release.qualification import qualification_plan

    context = resolve(certification_product)
    provider = Mock()
    plan = dict(context.describe(), workflows={"quality.yml": {"id": 8}}, repository_id=4)
    save_phase("qualification-progress", plan, runs=[19])
    tenant = {"full_name": PRODUCT, "id": 4}
    provider.run.return_value = dict(
        repository=tenant,
        head_repository=tenant,
        id=19,
        head_branch=context.source,
        head_sha=context.revision,
        event="push",
        workflow_id=8,
        path=".github/workflows/quality.yml",
        status="completed",
        conclusion="success",
    )
    monkeypatch.setattr("forge_release.qualification.require_local", Mock())
    args = provider, context.policy, PRODUCT, context.source, context.revision
    assert qualification_plan(*args, context=context)["hosted"][0]["run_id"] == 19
    provider.runs.assert_not_called()
    provider.run.return_value["workflow_id"] = 9
    with pytest.raises(ValueError, match="identity changed"):
        qualification_plan(*args, context=context)


@pytest.mark.parametrize("entry", ["release", "dashboard"])
@pytest.mark.parametrize("reply", ["y", ""])
def test_one_command_confirmation(
    certification_product: Path, monkeypatch: pytest.MonkeyPatch, entry: str, reply: str
) -> None:
    """Exercise discovery and the production session on both interactive surfaces."""
    from forge_release import cli, simple_ui

    expected = resolve(certification_product)
    calls = []

    def execute(args):
        assert args.action == "release" and args.repository == expected.repository
        assert args.version == expected.version and args.revision == expected.revision
        assert args.profile == expected.profile_name and args.run == []
        calls.append(args.approve)
        approval(args, {"revision": expected.revision, "target_revision": TARGET})
        return {"state": "verified"}

    monkeypatch.setattr("forge_core.terminal.enabled", lambda: False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    prompt = Mock(return_value=reply)
    if entry == "release":
        monkeypatch.setattr(console, "execute", execute)
        monkeypatch.setattr("builtins.input", prompt)
        monkeypatch.setattr("sys.argv", ["forge-release", "release", "--version", "2.4.0"])
        assert cli.main() == (0 if reply else 1)
    else:
        monkeypatch.setattr(simple_ui, "execute", execute)
        terminal = Mock()
        terminal.input = prompt
        simple_ui.start_release(console.options(["dashboard"]), terminal)
    prompt.assert_called_once()
    assert calls[0] is None and len(calls) == (2 if reply else 1)
    assert "--approve" not in str(prompt.call_args)


def test_json_session_authorization(
    certification_product: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from forge_release import cli

    plan = {"revision": resolve(certification_product).revision, "target_revision": TARGET}
    writes = Mock()

    def execute(args):
        approval(args, plan)
        writes()
        return {"state": "verified"}

    monkeypatch.setattr(console, "execute", execute)
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError("unexpected prompt")))
    command = ["forge-release", "release", "--version", "2.4.0", "--json"]
    monkeypatch.setattr("sys.argv", command)
    assert cli.main() == 2
    required = json.loads(capsys.readouterr().out)
    assert required["approval_required"] and required["session"]["state"] == "blocked"
    monkeypatch.setattr("sys.argv", [*command, "--approve", required["approval_token"]])
    plan["target_revision"] = "c" * 40
    assert cli.main() == 2
    changed = json.loads(capsys.readouterr().out)
    assert changed["approval_token"] != required["approval_token"]
    writes.assert_not_called()
    monkeypatch.setattr("sys.argv", [*command, "--approve", changed["approval_token"]])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["session"]["state"] == "verified"
    writes.assert_called_once()


@pytest.mark.parametrize("flag", ["--yes", "-y"])
def test_routine_confirmation(certification_product: Path, flag: str) -> None:
    """A changed plan must stop even in noninteractive automatic confirmation mode."""
    args = console.options(["release", "--json", flag])
    calls: list[str | None] = []
    prompt = Mock(side_effect=AssertionError("unexpected prompt"))

    def execute(request: argparse.Namespace) -> dict[str, str]:
        calls.append(request.approve)
        plan = {
            "operation": "release",
            "source": request.branch,
            "revision": request.revision,
            "target": "main",
            "target_revision": TARGET if len(calls) == 1 else "d" * 40,
            "publish": True,
        }
        approval(request, plan)
        return {"state": "verified"}

    with pytest.raises(ApprovalRequired) as changed:
        run_session(args, execute, prompt)
    assert len(calls) == 2 and calls[0] is None
    assert calls[1] and calls[1] != changed.value.token
    prompt.assert_not_called()


def test_routine_confirmation_scope(certification_product: Path) -> None:
    """Candidate, remediation and reconciliation challenges retain explicit authority."""
    with pytest.raises(SystemExit):
        console.options(["prepare-candidate", "-y"])
    with pytest.raises(SystemExit):
        console.options(["release", "--yes", "--approve", "prior"])
    args = console.options(["release", "--yes", "--json"])

    def execute(request: argparse.Namespace) -> dict[str, str]:
        approval(request, {"operation": "reconcile", "revision": request.revision})
        return {"state": "verified"}

    with pytest.raises(ApprovalRequired):
        run_session(args, execute)


def test_verified_recovery_choices(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Distinct signed identities require a choice. Duplicate observations do not."""
    from forge_release.discovery import AmbiguousProfile
    from forge_release.evidence import record
    from forge_release.profile_recovery import recover_profile, release_bindings

    directory = product.parent / "config/forgemetalware/profiles"
    (directory / "other.toml").write_text(PROFILE)
    (directory / "unrelated.toml").write_text(PROFILE)
    first = resolve(product, "acme").describe()
    second = resolve(product, "other").describe()
    scope = f"{PRODUCT}@2.4.0"
    record("release-session", scope, {"binding": first})
    record("release-progress", scope, {"binding": first})
    prompt = Mock(return_value="2")
    monkeypatch.setattr("builtins.input", prompt)

    def recover(override: str | None = None, *, interactive: bool = False) -> str:
        return recover_profile(
            PRODUCT,
            release_bindings(PRODUCT, "2.4.0"),
            override,
            interactive=interactive,
            root=product,
        )

    assert recover(interactive=True) == "acme"
    record("product-approval", scope, {"plan": second})
    with pytest.raises(AmbiguousProfile) as conflict:
        recover()
    assert conflict.value.names == ["acme", "other"]
    assert recover("other") == "other"
    with pytest.raises(ValueError, match="authenticated release identity"):
        recover("unrelated")
    prompt.assert_not_called()
    assert recover(interactive=True) == "other"
    prompt.assert_called_once()


def test_product_recovery_checks_override_before_hosted_access(
    certification_product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from forge_release.evidence import record

    context = resolve(certification_product)
    record("product-approval", f"{PRODUCT}@2.4.0", {"plan": context.describe()})
    directory = certification_product.parent / "config/forgemetalware/profiles"
    (directory / "other.toml").write_text(PROFILE)
    provider = Mock()
    monkeypatch.setattr(console, "GitHub", provider)
    command = ["resume-certification", "--version", "2.4.0", "--run", "12", "--json"]
    monkeypatch.setenv("FORGE_PROFILE", "other")
    with pytest.raises(ValueError, match="authenticated release identity"):
        console.execute(console.options(command))
    provider.assert_not_called()
    resume = Mock(return_value={"state": "pending"})
    monkeypatch.setattr("forge_release.product_certification.resume_product", resume)
    assert console.execute(console.options([*command, "--profile", "acme"]))["state"] == "pending"
    assert resume.call_args.args[2].describe() == context.describe()


def test_distribution_recovery_identity(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recover by original version even from a newer checkout, then check the hosted tag."""
    from forge_core.ecosystem import profiles
    from forge_release.evidence import record

    provider, _ = devcore_checkout(product, monkeypatch)
    context = resolve(product)
    repo = context.repository
    record("release-progress", f"{repo}@2.4.0", {"binding": context.describe()})
    directory = product.parent / "config/forgemetalware/profiles"
    (directory / "other.toml").write_bytes(profiles()["techforge"].read_bytes())
    (product / "pyproject.toml").write_text('[project]\nversion = "2.5.0"\n')
    command = ["resume-certification", "--version", "2.4.0", "--run", "12", "--json"]
    with pytest.raises(ValueError, match="authenticated release identity"):
        console.execute(console.options([*command, "--profile", "other"]))
    provider.revision = Mock(return_value=TARGET)
    provider.run = Mock()
    args = console.options(command)
    with pytest.raises(ValueError, match="authenticated release identity"):
        console.execute(args)
    assert args.profile == "techforge"
    provider.run.assert_not_called()
    provider.dispatch.assert_not_called()


def test_recovery_rejects_tampered_session(product: Path) -> None:
    from contextlib import closing

    from forge_release.evidence import database, record
    from forge_release.profile_setup import session_profile

    record("release-session", f"{PRODUCT}@2.4.0", {"binding": resolve(product).describe()})
    with closing(database()) as db, db:
        db.execute("UPDATE receipt_heads SET seal='invalid' WHERE kind='release-session'")
    with pytest.raises(ValueError, match="authentication failed"):
        session_profile(product, PRODUCT, "acme")


def test_legacy_distribution_selection(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A product enrollment is not an alternative distribution for an old release."""
    from forge_release.discovery import AmbiguousProfile
    from forge_release.profile_setup import certification_profile

    directory = product.parent / "config/forgemetalware/profiles"
    distribution = PROFILE.replace("acme/engine", PRODUCT)
    (directory / "engine.toml").write_text(distribution)
    command = [
        "resume-certification",
        "--repository",
        PRODUCT,
        "--version",
        "2.4.0",
        "--run",
        "42",
        "--json",
    ]
    prompt = Mock(side_effect=AssertionError("noninteractive recovery prompted"))
    monkeypatch.setattr("builtins.input", prompt)
    args = console.options(command)
    certification_profile(args, product.parent, local=False)
    assert args.profile == "engine"
    (directory / "second.toml").write_text(distribution)
    with pytest.raises(AmbiguousProfile) as conflict:
        certification_profile(console.options(command), product.parent, local=False)
    assert conflict.value.names == ["engine", "second"]
    with pytest.raises(ValueError, match="configured distribution"):
        certification_profile(
            console.options([*command, "--profile", "acme"]), product.parent, local=False
        )
    prompt.assert_not_called()


def test_fresh_distribution_profile_after_version_transition(
    product: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fresh planning recovers identity without reusing stale candidate authority."""
    from forge_release.profile_recovery import recover_profile

    devcore_checkout(product, monkeypatch)
    context = resolve(product)
    binding = dict(context.describe(), revision="1" * 40, engine_version="0.0.1")
    with pytest.raises(ValueError, match="authenticated release identity"):
        recover_profile(context.repository, [binding], None, interactive=False, root=product)
    assert recover_profile(
        context.repository, [binding], None, interactive=False, root=product, fresh=True
    ) == context.profile_name
    binding["policy_fingerprint"] = "0" * 64
    with pytest.raises(ValueError, match="authenticated release identity"):
        recover_profile(
            context.repository, [binding], None, interactive=False, root=product, fresh=True
        )


@pytest.mark.parametrize("changed", [False, True])
def test_self_upgrade_reconciles_only_engine_version(
    product: Path, monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    """A qualified self-upgrade cannot authorize unrelated checkout changes."""
    from dataclasses import replace

    from forge_release import session

    devcore_checkout(product, monkeypatch)
    context = replace(resolve(product), engine_version="2.3.0")
    bootstrap = product / "forge_ci/bootstrap.py"
    bootstrap.parent.mkdir(exist_ok=True)
    bootstrap.touch()
    current = replace(context, engine_version=context.version)
    if changed:
        current = replace(current, revision="1" * 40)
    monkeypatch.setattr(session, "quality_python", lambda root: Path("/python"))
    monkeypatch.setattr(type(context), "recheck", Mock())
    monkeypatch.setattr(type(context), "verify_files", Mock())
    monkeypatch.setattr(session, "resolve", Mock(return_value=current))
    monkeypatch.setattr(session.subprocess, "run", Mock(return_value=Mock(returncode=0)))
    if changed:
        with pytest.raises(ValueError, match="Release policy or checkout changed"):
            session.reconcile_environment(product, context)
    else:
        assert session.reconcile_environment(product, context) == current
