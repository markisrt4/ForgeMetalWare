"""Guard the engine package boundary and portable repository references."""

import importlib.resources
import re
import subprocess
from pathlib import Path

import pytest

from forge_ci.registry import permits, valid_repository

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "identifier",
    ["owner", "../repo", "owner/repo/extra", "owner/..", "owner/repo?ref=main"],
)
def test_invalid_github_repository(identifier):
    """Reject identifiers that cannot name one unambiguous repository."""
    assert not valid_repository(identifier)


def test_registry_requires_explicit_activation(tmp_path):
    """A fresh registry example never authorizes execution by default."""
    registry = tmp_path / "repositories.toml"
    example = (ROOT / "repositories.example.toml").read_text()
    assert valid_repository("example-org/sample-library")
    registry.write_text(example)
    assert not permits(registry, "sample-library", "feature/ci-onboarding")
    registry.write_text(example.replace("enabled = false", "enabled = true"))
    assert permits(registry, "sample-library", "feature/ci-onboarding")
    assert not permits(registry, "sample-library", "main")
    assert not permits(registry, "unknown", "feature/ci-onboarding")


def test_engine_package_contains_only_engine_resources():
    """Keep infrastructure and contributor tooling out of the installed engine."""
    package = importlib.resources.files("forge_ci_engine")
    assert {item.name for item in package.iterdir() if not item.name.startswith("_")} == {
        "check_docstrings.py",
        "check_markdown_links.py",
        "check_mermaid_legends.py",
        "environment.py",
        "stage_cache.py",
        "telemetry.py",
        "monitor.py",
        "history.py",
        "inputs.py",
        "incremental.py",
        "source_scope.py",
        "testmon_adapter.py",
        "install_quality_doxygen.sh",
        "parallel.py",
        "selection.py",
    }


def test_relocated_script_references():
    """Check literal repository paths used by workflows and service templates."""
    reference = re.compile(
        r"(?<![\w/-])(?:forge_ci_engine|infrastructure(?:/deployment)?|development)"
        r"/[\w.-]+\.(?:py|sh|service|timer|conf)"
    )
    sources = [
        *ROOT.glob(".github/**/*.yml"),
        *ROOT.glob("infrastructure/*.sh"),
        *ROOT.glob("infrastructure/deployment/*.service"),
        *ROOT.glob("development/*.sh"),
        *ROOT.glob("scripts/*.sh"),
    ]
    for source in sources:
        for path in reference.findall(source.read_text()):
            assert (ROOT / path).is_file(), f"{source.name} references missing {path}"


def test_tracked_files_omit_private_key_and_host_paths():
    """Detect credential markers and committed personal filesystem paths."""
    listing = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True)
    sensitive = re.compile(
        rb"-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----"
        rb"|/(?:home|Users)/[a-zA-Z0-9][\w.-]+/"
        rb"|(?:PART)?UUID=[0-9a-fA-F]{8}-[0-9a-fA-F-]{20,}"
    )
    for entry in listing.stdout.decode().split("\0"):
        path = ROOT / entry
        if path.is_file() and path != Path(__file__).resolve():
            assert not sensitive.search(path.read_bytes()), f"Private data in {entry}"


def test_static_profile_is_explicit_and_cannot_escape_checkout(tmp_path):
    from forge_ci.registry import static_profile

    registry = tmp_path / "repositories.toml"
    registry.write_text(
        "schema_version = 1\n[repositories.sample]\nenabled = false\n"
        'static = { root = "src/sample", docs = "docstrings", size_exceptions = true }\n'
    )
    assert static_profile(registry, "sample") == ("src/sample", "docstrings", "true")
    with pytest.raises(ValueError, match="requires a trusted static profile"):
        static_profile(registry, "unknown")
    registry.write_text(registry.read_text().replace("src/sample", "src/../sample"))
    with pytest.raises(ValueError, match="Invalid static profile"):
        static_profile(registry, "sample")
