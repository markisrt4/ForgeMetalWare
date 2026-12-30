"""Validate generated consumer provisioning templates."""

import tomllib
from pathlib import Path

import pytest

from forge_ci.onboarding_assessment import assess
from forge_ci.onboarding_templates import consumer_files


def test_consumer_files() -> None:
    """Generate matching static policy and a pinned checksum installer."""
    files = consumer_files("src/example", "interfaces", "example/dist", "0.10.2", manifest="a" * 64)
    config = tomllib.loads(files["forge-ci.toml"])
    assert config["quality"]["module_root"] == "src/example"
    assert config["documentation"]["interface_contracts"] is True
    installer = files["scripts/install_forge_ci.sh"]
    lock = tomllib.loads(files["ci/forge.lock"])
    assert lock == {"version": "0.10.2", "repository": "example/dist", "manifest": "a" * 64}
    assert "ci/forge.lock" in installer
    assert "FORGE_CI_MANIFEST_SHA256" in installer
    assert "sha256sum -c -" in installer
    assert "example/dist" not in installer
    assert "0.10.2" not in installer


def test_invalid_distribution() -> None:
    """Reject unsafe shell interpolation."""
    with pytest.raises(ValueError):
        consumer_files("src/example", "interfaces", "example/$(id)", "0.10.2")


def test_manual_workflow() -> None:
    """Generate manual read-only validation using the shared quality gate."""
    files = consumer_files("src/example", "interfaces", "example/dist", "0.10.2")
    workflow = files[".github/workflows/forge-quality.yml"]
    assert "workflow_dispatch:" in workflow
    assert "push:" not in workflow
    assert "contents: read" in workflow
    assert "bash ci/forge quality --check --plain" in workflow
    assert 'exec ci/forge validate "$@"' in files["ci/dev_check.sh"]
    assert "bash ci/setup_quality_env.sh" in workflow
    assert "bash scripts/install_forge_ci.sh" in files["ci/setup_quality_env.sh"]


@pytest.mark.parametrize("language", ["c", "cpp", "mixed"])
def test_native_templates(language: str) -> None:
    """Generate explicit native settings and hosted tool provisioning."""
    files = consumer_files(
        "src/example",
        "interfaces",
        "example/dist",
        "0.10.2",
        language=language,
        native_root="native/src",
        cmake_directory="native",
    )
    config = tomllib.loads(files["forge-ci.toml"])
    assert config["language"] == language
    assert config["native"]["source_roots"] == ["native/src"]
    assert config["native"]["build"]["source_directory"] == "native"
    assert "clang-format-18" in files[".github/workflows/forge-quality.yml"]
    assert "doxygen" in files[".github/workflows/forge-quality.yml"]
    assert config["native"]["documentation"]["config"] == "Doxyfile"
    assert "PROJECT_NAME" in files["Doxyfile"]


@pytest.mark.parametrize("extras", [[], ["dev"], ["quality"], ["dev", "quality"]])
def test_discovered_extras(extras: list[str]) -> None:
    """Request only declared extras during provisioning."""
    files = consumer_files("library", "docstrings", "example/dist", "0.10.2", quality_extras=extras)
    workflow = files[".github/workflows/forge-quality.yml"]
    assert tomllib.loads(files["forge-ci.toml"])["consumer"]["extras"] == extras
    assert "bash ci/setup_quality_env.sh" in workflow
    setup = files["ci/setup_quality_env.sh"]
    assert setup.index("--help") < setup.index("bash scripts/install_forge_ci.sh --consumer")
    assert "ci/forge consumer-setup" in files["scripts/install_forge_ci.sh"]


def test_generated_workflow_validates_first_pull_request() -> None:
    """First PR must validate without waiting for registry enrollment."""
    from forge_ci.onboarding_templates import consumer_files

    files = consumer_files("package", "docstrings", "example/forge-ci", "0.10.3", quality_extras=[])
    workflow = files[".github/workflows/forge-quality.yml"]
    assert "  pull_request:" in workflow
    assert "bash ci/setup_quality_env.sh" in workflow
    assert tomllib.loads(files["forge-ci.toml"])["consumer"]["extras"] == []
    assert "forge-ci setup --extra" not in workflow


@pytest.mark.parametrize("language", ["python", "c", "cpp", "mixed"])
def test_provisioned_checkout_assessment(tmp_path: Path, language: str) -> None:
    """Exercise generated policy, workflow and documentation assessment together."""
    files = consumer_files(
        "library",
        "docstrings",
        "example/dist",
        "0.10.3",
        language=language,
        quality_extras=[],
        native_root="native",
        cmake_directory="native",
    )
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    if language in {"python", "mixed"}:
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'example'\n")
        source = tmp_path / "library"
        source.mkdir()
        (source / "__init__.py").write_text('"""! @brief Example library."""\n')
    if language != "python":
        native = tmp_path / "native"
        native.mkdir()
        (native / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\n")
    report = assess(tmp_path)
    assert report["language"] == language
    assert not report["findings"]
    assert report["certified"] is False
    workflow = files[".github/workflows/forge-quality.yml"]
    assert "pull_request:" in workflow
    assert "forge-ci setup --extra" not in workflow
    assert ("Install native tools" in workflow) is (language != "python")
