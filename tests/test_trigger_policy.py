"""Verify automatic validation is opt-in for feature branches."""

from forge_ci.registry import permits, permits_validation
from forge_ci.trigger_policy import permits_push


def test_push_policy(tmp_path):
    """Default branches run read-only validation; feature pushes do not."""
    registry = tmp_path / "repositories.toml"
    registry.write_text("schema_version = 1\n[repositories.example]\nenabled = true\n")
    assert permits_push(registry, "example", "main", "main")
    assert not permits_push(registry, "example", "feature/test", "main")
    assert not permits_push(registry, "unknown", "main", "main")
    registry.write_text(
        "schema_version = 1\n[repositories.example]\nenabled = true\n"
        "feature_push = true\ndefault_branch_push = false\n"
    )
    assert permits_push(registry, "example", "feature/test", "main")
    assert not permits_push(registry, "example", "main", "main")


def test_agent_requires_opt_in(tmp_path):
    """An authorized branch alone does not enable agent dispatch."""
    registry = tmp_path / "repositories.toml"
    policy = 'schema_version = 1\n[repositories.example]\nagent_branches = ["feature/test"]\n'
    registry.write_text(policy)
    assert not permits(registry, "example", "feature/test", agent=True)
    registry.write_text(policy + "agent_dispatch = true\n")
    assert permits(registry, "example", "feature/test", agent=True)


def test_manual_validation_is_independent_of_push_policy(tmp_path):
    """Registered Python consumers remain available for manual validation."""
    registry = tmp_path / "repositories.toml"
    registry.write_text(
        "schema_version = 1\n[repositories.example]\n"
        'adapter = "python"\nenabled = false\n'
        '[repositories.android]\nadapter = "android"\n'
    )
    assert permits_validation(registry, "example")
    assert not permits_push(registry, "example", "main", "main")
    assert not permits_validation(registry, "android")
    assert not permits_validation(registry, "unknown")
