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


def test_independent_preflight(product: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = resolve(product)
    provider = Mock(repository=PRODUCT, base="repos/acme/widget")
    provider.identity.return_value = {"permissions": {"push": True}}
    provider.revision.side_effect = [context.revision, TARGET]
    monkeypatch.setattr("forge_release.preflight.request", Mock(return_value={"status": "ahead"}))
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
