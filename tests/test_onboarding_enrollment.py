"""Test safe and repeatable registry proposal generation."""

from pathlib import Path

import pytest

from forge_ci.onboarding_enrollment import enroll, enrollment, propose
from forge_ci.registry import repository_entry


def test_enrollment(tmp_path: Path) -> None:
    """Preserve the live registry and generate a disabled enrollment."""
    registry = tmp_path / "repositories.toml"
    original = "schema_version = 1\n[repositories]\n"
    registry.write_text(original, encoding="utf-8")
    assert enroll(registry, "example/library", "main", "src/library", "interfaces")
    assert registry.read_text(encoding="utf-8") == original
    proposal = registry.with_name("repositories.toml.onboarding")
    assert repository_entry(proposal, "library")["enabled"] is False
    assert not enroll(registry, "example/library", "main", "src/library", "interfaces")
    with pytest.raises(ValueError, match="differs"):
        enroll(registry, "example/library", "main", "src/other", "interfaces")


def test_proposal_symlink(tmp_path: Path) -> None:
    """Reject a proposal redirected outside the registry."""
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    proposal = registry.with_name("repositories.toml.onboarding")
    proposal.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="symlink"):
        enroll(registry, "example/library", "main", "src/library", "interfaces")


def test_native_enrollment(tmp_path: Path) -> None:
    """Keep native enrollment disabled until reviewed."""
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    assert enroll(registry, "example/native", "main", "src", "interfaces", language="cpp")
    entry = repository_entry(registry.with_name("repositories.toml.onboarding"), "native")
    assert entry["adapter"] == "native"
    assert entry["enabled"] is False


def test_native_authorization(tmp_path: Path) -> None:
    """Require explicit native enrollment rather than a repository name list."""
    from forge_ci.registry import permits_native_validation

    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    assert not permits_native_validation(registry, "native")
    assert enroll(registry, "example/native", "main", "src", "interfaces", language="mixed")
    proposal = registry.with_name("repositories.toml.onboarding")
    assert permits_native_validation(proposal, "native")
    assert not permits_native_validation(proposal, "unknown")


def test_empty_quality_extras(tmp_path: Path) -> None:
    """Preserve an explicit empty extras list in the trusted registry."""
    from forge_ci.registry import quality_extras

    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    assert enroll(registry, "example/library", "main", "library", "docstrings", quality_extras=[])
    proposal = registry.with_name("repositories.toml.onboarding")
    assert quality_extras(proposal, "library") == ""


def test_branch_enrollment_proposal_excludes_release_sync(tmp_path: Path) -> None:
    """Keep an explicit development branch eligible for reviewed validation only."""
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n", encoding="utf-8")
    assert enroll(
        registry,
        "example/library",
        "feature/ci-onboarding",
        "src/library",
        "docstrings",
        language="mixed",
        quality_extras=["dev"],
        validation_only=True,
    )
    entry = repository_entry(registry.with_name("repositories.toml.onboarding"), "library")
    assert entry["branches"] == ["feature/ci-onboarding"]
    assert entry["enabled"] is False
    assert entry["agent_dispatch"] is False
    assert entry["native_validation"] is True
    assert "release" not in entry


@pytest.mark.parametrize("language", ["c", "cpp", "mixed"])
def test_trusted_scopes(tmp_path: Path, language: str) -> None:
    """Round-trip both source scopes and reject native drift before execution."""
    from forge_ci.consumer_policy import defaults, render_policy
    from forge_ci.hosted_static import plan
    from forge_ci.registry import static_profile
    from forge_ci.static_policy import verify_static_policy

    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n")
    native = ["include", "src", "tests", "apps"]
    modules = ["tools/builder", "python/earthforge", "browser", "scripts"]
    assert enroll(
        registry,
        "example/sample",
        "main",
        modules[0],
        "interfaces",
        language=language,
        native_roots=native,
        module_roots=modules,
    )
    proposal = tmp_path / "repositories.toml.onboarding"
    profile = static_profile(proposal, "sample")
    config = tmp_path / "forge-ci.toml"
    settings = defaults(language, "library", modules, native, ".", [])
    config.write_text(render_policy(settings))
    verify_static_policy(tmp_path, *profile, doxygen=language == "mixed", interfaces=True)
    if language == "mixed":
        for name in modules + native:
            (tmp_path / name).mkdir(parents=True)
        commands = plan(tmp_path, proposal, "sample", tmp_path)
        for name in modules:
            assert sum(str(tmp_path / name) in command for command in commands) == 2
        settings["quality"]["module_roots"] = modules[:-1]
        config.write_text(render_policy(settings))
        with pytest.raises(ValueError, match="module_roots"):
            verify_static_policy(tmp_path, *profile, doxygen=True, interfaces=True)
    settings["native"]["source_roots"] = native[:-1]
    config.write_text(render_policy(settings))
    with pytest.raises(ValueError, match="native.source_roots"):
        verify_static_policy(tmp_path, *profile)


@pytest.mark.parametrize("roots", [[], ["src", "src"], ["src", "../escape"], ["/tmp"]])
def test_unsafe_scopes(tmp_path: Path, roots: list[str]) -> None:
    """Reject every malformed scope before writing a proposal."""
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n")
    with pytest.raises(ValueError):
        enroll(
            registry,
            "example/lib",
            "main",
            "src",
            "interfaces",
            language="mixed",
            native_roots=roots,
        )
    assert not (tmp_path / "repositories.toml.onboarding").exists()


def test_incremental_proposal(tmp_path: Path) -> None:
    """Extend pending enrollment without touching the live registry or preview."""
    registry = tmp_path / "repositories.toml"
    original = "schema_version = 1\n[repositories]\n"
    registry.write_text(original)
    output = registry.with_name("repositories.toml.onboarding")
    math = enrollment("example/math", "main", "src", "interfaces", language="cpp")
    earth = enrollment("example/earth", "main", "src", "interfaces", language="cpp")
    assert propose(registry, {"math": math}, apply=True)[1]
    previous = output.read_bytes()
    assert not propose(registry, {"earth": earth})[1]
    assert output.read_bytes() == previous
    assert propose(registry, {"earth": earth}, apply=True)[1]
    combined = output.read_bytes()
    assert repository_entry(output, "math") == math
    assert repository_entry(output, "earth") == earth
    assert not propose(registry, {"math": math}, apply=True)[1]
    assert output.read_bytes() == combined
    with pytest.raises(ValueError, match="differs"):
        propose(registry, {"math": math | {"branches": ["other"]}}, apply=True)
    assert output.read_bytes() == combined
    assert registry.read_text() == original
    output.unlink()
    assert propose(registry, {"math": math, "earth": earth}, apply=True)[1]
    assert output.read_bytes() == combined
    registry.write_text(original + "# changed base\n")
    with pytest.raises(ValueError, match="differs from live registry"):
        propose(registry, {"math": math}, apply=True)
    assert output.read_bytes() == combined
