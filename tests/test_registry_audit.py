"""Exercise read-only registry auditing."""

from pathlib import Path

from forge_ci.registry_audit import audit


def test_registry_audit(tmp_path: Path) -> None:
    """Report invalid policy without modifying the registry."""
    registry = tmp_path / "repositories.toml"
    original = (
        'schema_version = 1\n[repositories.good]\nadapter = "native"\n'
        'enabled = false\n[repositories.bad]\nadapter = "native"\n'
        'enabled = "false"\n'
    )
    registry.write_text(original, encoding="utf-8")
    assert audit(registry) == [{"repository": "bad", "error": "enabled must be a boolean"}]
    assert registry.read_text(encoding="utf-8") == original


def test_current_registry() -> None:
    """Keep the checked-in registry compatible with the audit."""
    registry = Path(__file__).resolve().parents[1] / "repositories.toml"
    assert audit(registry) == []
