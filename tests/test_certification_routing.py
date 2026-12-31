"""Exercise authorization before downstream jobs run."""

from pathlib import Path

import pytest

from forge_ci.consumer_policy import defaults, render_policy
from forge_ci.onboarding_enrollment import enroll
from forge_ci.static_policy import certification_language


@pytest.mark.parametrize("language", ["python", "c", "cpp", "mixed"])
def test_certification_route(tmp_path: Path, language: str) -> None:
    """Bind the route to trusted scopes and reject missing secondary roots."""
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories]\n")
    modules = ["tools/builder", "python/library"]
    native = ["include", "src"]
    for name in modules + native:
        (tmp_path / name).mkdir(parents=True)
    enroll(
        registry,
        "example/library",
        "main",
        modules[0] if language in ("python", "mixed") else native[0],
        "interfaces",
        language=language,
        module_roots=modules,
        native_roots=native,
    )
    proposal = tmp_path / "repositories.toml.onboarding"
    config = tmp_path / "forge-ci.toml"
    settings = defaults(language, "library", modules, native, ".", [])
    config.write_text(render_policy(settings))
    assert certification_language(tmp_path, proposal, "library") == language
    secondary = tmp_path / (modules[-1] if language == "python" else native[-1])
    secondary.rmdir()
    secondary.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="certification root"):
        certification_language(tmp_path, proposal, "library")
    if language == "mixed":
        settings["language"] = "python"
        config.write_text(render_policy(settings))
        with pytest.raises(ValueError, match="language"):
            certification_language(tmp_path, proposal, "library")


@pytest.mark.parametrize("adapter", ["native", "python"])
def test_mixed_requires_both_permissions(tmp_path: Path, adapter: str) -> None:
    """A single adapter cannot authorize mixed execution."""
    registry = tmp_path / "repositories.toml"
    registry.write_text(f'schema_version = 1\n[repositories.lib]\nadapter = "{adapter}"\n')
    (tmp_path / "forge-ci.toml").write_text('schema_version = 1\nlanguage = "mixed"\n')
    with pytest.raises(ValueError, match="not authorized"):
        certification_language(tmp_path, registry, "lib")
