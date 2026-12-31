"""Exercise trusted workflow safety without remote writes."""

import os
import subprocess
from pathlib import Path

import pytest

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/ruff-quality.yml"


@pytest.mark.parametrize(
    ("branch", "default", "protected", "requested", "allowed"),
    [
        ("main", "main", "false", "true", False),
        ("master", "main", "false", "true", False),
        ("release/v1", "main", "false", "true", False),
        ("stable", "stable", "false", "true", False),
        ("feature/test", "main", "true", "true", False),
        ("feature/test", "main", "false", "false", False),
        ("feature/test", "main", "false", "true", True),
        ("feature/test", "main", "null", "true", False),
    ],
)
@pytest.mark.parametrize("repository", ["libNetworkForge", "libWeatherForge"])
def test_authorization(tmp_path, branch, default, protected, requested, allowed, repository):
    """Execute the actual workflow policy with a mocked GitHub API."""
    workflow = WORKFLOW.read_text()
    policy = workflow.split("  authorize:\n", 1)[1].split("  quality:\n", 1)[0]
    script = policy.split("      - id: policy\n", 1)[1].split("        run: |\n", 1)[1]
    script = "\n".join(line[10:] for line in script.splitlines())
    gh = tmp_path / "gh"
    gh.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        '*default_branch*) echo "$MOCK_DEFAULT";;\n'
        '*protected*) echo "$MOCK_PROTECTED";;\n'
        "*) exit 1;;\nesac\n"
    )
    gh.chmod(0o700)
    output = tmp_path / "output"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "TARGET_REPO": repository,
        "GITHUB_REPOSITORY_OWNER": "example-org",
        "TARGET_BRANCH": branch,
        "REQUESTED": requested,
        "LANGUAGE": "python",
        "MOCK_DEFAULT": default,
        "MOCK_PROTECTED": protected,
        "GITHUB_OUTPUT": str(output),
    }
    subprocess.run(["bash", "-c", script], env=env, cwd=tmp_path, check=True)
    expected = allowed and repository == "libNetworkForge"
    assert output.read_text().splitlines()[-1] == f"apply={str(expected).lower()}"


def test_publish_requires_all_validation_jobs():
    """Guard the actual workflow dependency graph and success conditions."""
    workflow = WORKFLOW.read_text()
    publish = workflow.split("  publish:\n", 1)[1].split("    runs-on:", 1)[0]
    assert "needs: [authorize, quality, static, types, unit, build, specialized]" in publish
    for job in ("authorize", "quality", "static", "types", "unit", "specialized"):
        assert f"needs.{job}.result == 'success'" in publish
    assert "needs.build.result == 'success'" in publish
    assert "inputs.repository == 'OpenRoadCode' && needs.build.result == 'skipped'" in publish
    assert "needs.authorize.outputs.apply == 'true'" in publish
    assert "needs.quality.outputs.changed == 'true'" in publish
    assert "!cancelled()" in publish


@pytest.mark.parametrize("agent", ["true", "false"])
def test_agent_authorization_checks_out_exact_ancestor(tmp_path, agent):
    """Execute the workflow authorization against a branch that advanced."""
    branch = "feature/noaa-rf-weather-provider"
    source = tmp_path / "upstream"
    source.mkdir()
    subprocess.run(["git", "init", "-b", branch], cwd=source, check=True)
    config = source / "forge-ci.toml"
    config.write_text('schema_version = 1\nlanguage = "python"\n')
    subprocess.run(["git", "add", config.name], cwd=source, check=True)

    def commit(message):
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.org",
                "commit",
                "-am",
                message,
            ],
            cwd=source,
            check=True,
        )
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()

    requested = commit("Initial policy")
    config.write_text('schema_version = 1\nlanguage = "cpp"\n')
    newer = commit("Update policy")
    assert newer != requested
    (tmp_path / "repositories.toml").write_text(
        (WORKFLOW.parents[2] / "repositories.toml")
        .read_text()
        .replace("agent_dispatch = false", "agent_dispatch = true")
    )
    script = WORKFLOW.read_text().split("      - id: language\n", 1)[1]
    script = script.split("      - id: policy\n", 1)[0].split("        run: |\n", 1)[1]
    script = "\n".join(line[10:] for line in script.splitlines())
    output = tmp_path / "output"
    env = {
        **os.environ,
        "PYTHONPATH": str(WORKFLOW.parents[2]),
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.{source}.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/markisrt4/OpenRoadCode.git",
        "GITHUB_REPOSITORY_OWNER": "markisrt4",
        "TARGET_REPO": "OpenRoadCode",
        "TARGET_BRANCH": branch,
        "AGENT_DISPATCH": agent,
        "EXPECTED_SHA": requested,
        "GITHUB_OUTPUT": str(output),
    }
    subprocess.run(["bash", "-c", script], env=env, cwd=tmp_path, check=True)
    assert output.read_text().splitlines() == [
        "language=python",
        f"revision={requested}",
    ]


@pytest.mark.parametrize(
    "name",
    ["static", "types", "unit", "build", "specialized"],
)
def test_downstream_validation_pins_revision(name):
    """Prevent downstream jobs from reverting to branch-head validation."""
    workflow = WORKFLOW.with_name(f"{name}-validation.yml").read_text()
    depth = 2 if name == "static" else 1
    assert f'fetch --depth {depth} --no-tags origin "$REVISION"' in workflow
    assert "checkout --detach FETCH_HEAD" in workflow
    assert "rev-parse HEAD" in workflow


@pytest.mark.parametrize("name", ["build", "types", "unit", "specialized"])
def test_legacy_installers_inherit_distribution_repository(name):
    """Provide the release bootstrap configuration to every job step."""
    workflow = WORKFLOW.with_name(f"{name}-validation.yml").read_text()
    assert (
        "    env:\n"
        "      FORGE_CI_DIST_REPOSITORY: ${{ vars.FORGE_CI_DIST_REPOSITORY }}\n" in workflow
    )


def test_hosted_quality_extras(tmp_path):
    """Use registry extras and reject malformed dependency selectors."""
    from forge_ci.registry import quality_extras

    registry = WORKFLOW.parents[2] / "repositories.toml"
    assert quality_extras(registry, "libWeatherForge") == "dev,quality,api,moon,radar"
    assert quality_extras(registry, "libSDRForge") == "dev,quality"
    invalid = tmp_path / "repositories.toml"
    invalid.write_text('schema_version = 1\n[repositories.example]\nquality_extras = ["bad]"]\n')
    with pytest.raises(ValueError, match="Invalid quality extras"):
        quality_extras(invalid, "example")


@pytest.mark.parametrize("name", ["static", "types", "unit", "build", "specialized"])
def test_child_registry_authorization(name):
    """Require trusted registry authorization before consumer checkout."""
    workflow = (WORKFLOW.parent / f"{name}-validation.yml").read_text()
    assert "permits_validation" in workflow
    assert workflow.index("actions/checkout@") < workflow.index("permits_validation")
    assert workflow.index("permits_validation") < workflow.index("git init")
    assert 'case "$TARGET_REPO/$TARGET_BRANCH" in' not in workflow


def test_empty_extras_provisioning():
    """Avoid constructing an empty editable extras selector."""
    action = (WORKFLOW.parents[2] / ".github/actions/provision-quality/action.yml").read_text()
    assert 'or ["--no-extras"]' in action
    assert "pip install -e" not in action
    assert 'str(verifier), "check", *flags' in action


def test_release_publication_precedes_consumer_preflight():
    """Keep producer publication independent of consumer rollout failures."""
    workflow = WORKFLOW.with_name("package-release.yml").read_text()
    publication, certification = workflow.split("\n  certify:\n", 1)
    assert "needs: publish" in certification
    producer_steps = (
        "hosted_artifacts.py candidate",
        "Bind CLI approval to the exact revision and assets",
        "Check distribution credentials",
        "bash development/publish_distribution.sh private",
        "bash development/publish_distribution.sh public",
        "Record verified publication",
    )
    offsets = [publication.index(step) for step in producer_steps]
    assert offsets == sorted(offsets)
    consumer_steps = (
        "bash development/preflight_release_consumers.sh",
        "bash development/configure_release_ssh.sh",
        "bash development/sync_release_pins.sh",
        "bash development/validate_release_consumers.sh",
    )
    assert all(step not in publication for step in consumer_steps)
    offsets = [certification.index(step) for step in consumer_steps]
    assert offsets == sorted(offsets)
    assert certification.index("hosted_artifacts.py candidate") < offsets[0]
    publish = WORKFLOW.parents[2] / "development/publish_distribution.sh"
    script = publish.read_text()
    assert script.index("git/matching-refs") < script.index("gh release create")
    assert "verify_release_copy" in script and "gh release upload" not in script
    assert "Consumer certification: failed" in workflow


def test_static_probe_cleanup_is_immediate():
    """Avoid waiting for the disposable probe to exit voluntarily."""
    workflow = WORKFLOW.with_name("static-validation.yml").read_text()
    assert workflow.count('rm -f --time 0 "$name"') == 2
    assert '[[ "$actual" == "$parent/"* ]]' in workflow


def test_native_workflow_owns_only_native_validation():
    """Keep native execution independent of dedicated Python gates."""
    workflow = WORKFLOW.with_name("native-validation.yml").read_text()
    assert "native_container hosted" in workflow
    assert "native_container python" not in workflow
    assert "python_status" not in workflow
    assert 'test "$native_status" = 0' in workflow


def test_resume_certification_preserves_release():
    """Keep certification-only recovery independent of publication and pin writes."""
    workflow = WORKFLOW.with_name("resume-release.yml").read_text()
    assert "FORGE_CI_CERTIFICATION_RUN_ID:" in workflow
    assert workflow.count("if: ${{ !inputs.certification_only }}") == 2
    assert "gh release create" not in workflow
    assert "sha256sum --strict -c SHA256SUMS" in workflow
    assert "commits/tags/$tag" in workflow
    assert ".head_sha == $revision" in workflow
    assert "gh release upload" not in workflow
    assert "git push" not in workflow


@pytest.mark.parametrize(
    ("name", "output"),
    [
        ("build", "fromJSON(needs.python-matrix.outputs.versions)"),
        ("types", "fromJSON(needs.python-matrix.outputs.versions)"),
        ("unit", "fromJSON(needs.python-matrix.outputs.versions)"),
        ("specialized", "needs.python-matrix.outputs.preferred"),
    ],
)
def test_hosted_matrix_is_shared(name: str, output: str) -> None:
    """Require the exact-revision selector before starting hosted validation."""
    workflow = WORKFLOW.with_name(f"{name}-validation.yml").read_text()
    assert "uses: ./.github/workflows/python-matrix.yml" in workflow
    assert "needs: python-matrix" in workflow
    assert output in workflow
    assert "runs-on: ubuntu-24.04" in workflow


def test_hosted_matrix_authorizes_before_fetching_manifest() -> None:
    """Constrain matrix inputs to the trusted actor and repository registry."""
    workflow = WORKFLOW.with_name("python-matrix.yml").read_text()
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "vars.FORGE_CI_ACTOR" in workflow
    assert "vars.FORGE_AGENT_ACTOR" in workflow
    assert workflow.index("permits_validation") < workflow.index("git init")
    assert workflow.index("git -C source rev-parse HEAD") < workflow.index(
        "development/python_matrix.py"
    )


def test_status_reporting_uses_a_consumer_scoped_app_token() -> None:
    """Mint a status-only token after checking the authorized revision."""
    workflow = WORKFLOW.read_text()
    report = workflow.split("  report:\n", 1)[1].split("  summary:\n", 1)[0]

    assert "github.ref == 'refs/heads/main'" in report
    assert 'test "$AUTHORIZATION" = success' in report
    assert report.index('test "$AUTHORIZATION" = success') < report.index(
        "uses: actions/create-github-app-token@"
    )
    assert "owner: ${{ github.repository_owner }}" in report
    assert "repositories: ${{ inputs.repository }}" in report
    assert "permission-statuses: write" in report
    assert "GH_TOKEN: ${{ steps.status-token.outputs.token }}" in report
    assert "FORGE_QUALITY_TOKEN" not in report


@pytest.mark.parametrize("language", ["python", "cpp", "c", "mixed"])
@pytest.mark.parametrize("failure", ["none", "native", "specialized"])
def test_combined_gate(tmp_path, language, failure):
    """Require both pipelines for mixed repositories and preserve pure modes."""
    workflow = WORKFLOW.read_text()
    gate = workflow.split("  gate:\n", 1)[1].split("  report:\n", 1)[0]
    script = gate.split("        run: |\n", 1)[1]
    script = "\n".join(line[10:] for line in script.splitlines())
    python = language in {"python", "mixed"}
    native = language != "python"
    env = {
        **os.environ,
        "AUTHORIZATION": "success",
        "TARGET_REPO": "OpenRoadCode",
        "TARGET_BRANCH": "feature/test",
        "REVISION": "a" * 40,
        "LANGUAGE": language,
        "NATIVE": "success" if native else "skipped",
        "QUALITY": "success" if python else "skipped",
        "STATIC": "success" if python else "skipped",
        "TYPES": "success" if python else "skipped",
        "UNIT": "success" if python else "skipped",
        "SPECIALIZED": "success" if python else "skipped",
        "BUILD": "skipped",
        "PUBLISH": "skipped",
        "CHANGED": "false",
    }
    if failure != "none":
        env[failure.upper()] = "failure"
    result = subprocess.run(["bash", "-c", script], env=env, cwd=tmp_path, check=False)
    assert (result.returncode == 0) is (failure == "none")


def test_mixed_dispatch_preserves_python_jobs():
    """Mixed validation must not bypass any downstream Python gate."""
    workflow = WORKFLOW.read_text()
    for name in ("static", "types", "unit", "build", "specialized"):
        job = workflow.split(f"  {name}:\n", 1)[1].split("    uses:", 1)[0]
        assert "needs: [authorize, quality]" in job
        assert "needs.authorize.outputs.language == 'mixed'" in job
    native = WORKFLOW.with_name("native-validation.yml").read_text()
    assert "native_container hosted" in native
    assert "native_container python" not in native


def test_release_dispatch_has_read_only_verification():
    """The CI actor must verify a manual release run without entering correction."""
    workflow = WORKFLOW.with_name("self-quality.yml").read_text()
    verify, correct = workflow.split("\n  correct:\n")
    assert "github.event_name == 'workflow_dispatch' ||" in verify
    assert "startsWith(github.ref" not in verify
    assert "if: github.event_name == 'push' &&" in correct
    assert "workflow_dispatch" not in correct
    assert "contents: read" in verify and "contents: write" not in verify
    assert "persist-credentials: false" in verify
    assert "refs/heads/release/" not in correct
    assert (
        "github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/heads/feature/')"
        in correct
    )


def test_native_image_provides_host_readiness_python():
    """Both OCI runtimes need a working python command during native preflight."""
    image = WORKFLOW.parents[2] / "development/containers/native/Containerfile"
    text = image.read_text()
    assert "python-is-python3" in text
    assert "RUN python --version" in text


def test_native_image_provides_runtime_dependencies():
    """Mounted Forge source requires all declared runtime packages in the OCI image."""
    import tomllib

    from packaging.requirements import Requirement

    root = WORKFLOW.parents[2]
    image = (root / "development/containers/native/Containerfile").read_text()
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    names = {Requirement(dep).name.lower() for dep in project["dependencies"]}
    for name in names:
        package = "yaml" if name == "pyyaml" else name
        assert f"python3-{package}" in image.split()
    assert 'python -c "import packaging, rich, yaml"' in image
    certify = (root / "development/containers/native/certify.py").read_text()
    assert "import forge_ci.cli; import forge_ci.consumer" in certify


def test_package_validation_provisions_native_tools():
    """Release-mode pytest cannot qualify a runner that skips native integration tests."""
    workflow = WORKFLOW.with_name("platform-package.yml").read_text()
    provisioning = workflow.split("- name: Install native qualification tools", 1)[1]
    install, validate = provisioning.split("- name: Validate and package", 1)
    assert "sudo apt-get update" in install
    for tool in (
        "clang",
        "clang-format",
        "clang-tidy",
        "gcc",
        "g++",
        "cmake",
        "make",
        "doxygen",
        "graphviz",
    ):
        assert tool in install.split()
    assert "development/package_candidate.sh" in validate


def test_self_correction_scope_and_order() -> None:
    """Run formatting before immutable verification even with advisory findings."""
    workflow = WORKFLOW.with_name("self-quality.yml").read_text()
    correct = workflow.split("\n  correct:\n")[1]
    roots = correct.split('export CORRECTION_ROOTS="')[1].split('"')[0].split()
    assert {
        "forge_ci",
        "forge_ci_engine",
        "forge_core",
        "forge_release",
        "forge_design",
        "forge_audit",
    } <= set(roots)
    assert 'roots = set(os.environ["CORRECTION_ROOTS"].split())' in correct
    assert "path.parts[0] not in roots" in correct
    steps = [
        '--fix-only --no-unsafe-fixes "${roots[@]}"',
        'ruff format --line-length 100 "${roots[@]}"',
        "forge-ci quality --check --plain",
        "git diff --cached --binary | cmp",
        "commit -m",
        "push origin",
    ]
    offsets = [correct.index(step) for step in steps]
    assert offsets == sorted(offsets)


def test_reusable_artifact_boundaries() -> None:
    """Credentialed jobs must load only pinned tooling and never qualify caller code."""
    guard = WORKFLOW.with_name("release-tooling.yml").read_text()
    assert ".path == ($prefix + .sha)" in guard and "GITHUB_TRIGGERING_ACTOR" in guard
    for role in ("publish", "certify"):
        workflow = WORKFLOW.with_name(role + "-artifacts.yml").read_text()
        assert "workflow_call:" in workflow and "workflow_dispatch:" not in workflow
        assert "uses: ./.github/workflows/release-tooling.yml" in workflow
        assert "ref: ${{ needs.tooling.outputs.sha }}" in workflow
        assert "python -I engine/development/hosted_artifacts.py " + role in workflow
        assert ("contents: write" in workflow) == (role == "publish")
        assert "secrets:" not in workflow and "pip install" not in workflow
