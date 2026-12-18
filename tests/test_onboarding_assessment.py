"""Regression tests for read-only standards assessment and safe migration."""

from pathlib import Path

import pytest

from forge_ci.onboarding_assessment import assess
from forge_ci_engine.check_docstrings import documentation_fixes


@pytest.mark.parametrize(
    ("language", "native"),
    [("python", False), ("c", True), ("cpp", True), ("mixed", True)],
)
def test_languages_report_applicable_requirements(
    tmp_path: Path, language: str, native: bool
) -> None:
    """Only native profiles require native quality gates."""
    (tmp_path / "forge-ci.toml").write_text(f'schema_version = 1\nlanguage = "{language}"\n')
    report = assess(tmp_path)
    assert ("native_build" in report["requirements"]) is native
    assert ("ruff_check" in report["requirements"]) is (language in {"python", "mixed"})
    assert report["certified"] is False


def test_doxygen_migration_is_classified_by_actual_recheck(tmp_path: Path) -> None:
    """Missing semantic parameter descriptions are never marked safe."""
    source = tmp_path / "source"
    source.mkdir()
    module = source / "api.py"
    module.write_text(
        '"""Example public API."""\n'
        "def convert(value: float) -> float:\n"
        '    """Return the converted measurement."""\n'
        "    return value\n"
    )
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n'
        'doxygen_root = "source"\n'
        '[quality]\nmodule_root = "source"\n'
    )
    before = module.read_bytes()
    report = assess(tmp_path)
    assert before == module.read_bytes()
    docs = [item for item in report["findings"] if item["rule"] == "doxygen_docstrings"]
    assert any(item["automatic"] for item in docs)
    assert any(not item["automatic"] for item in docs)
    corrected = documentation_fixes(module, root=source)
    assert '"""! @brief' in corrected
    assert "return value" in corrected


def test_mermaid_legend_and_broken_links(tmp_path: Path) -> None:
    """Keep content violations reviewable rather than inserting filler."""
    (tmp_path / "docs.md").write_text(
        "# Architecture\n\n```mermaid\nflowchart LR\nA --> B\n```\n\n[Bad link](missing.md)\n"
    )
    report = assess(tmp_path)
    rules = {item["rule"] for item in report["findings"]}
    assert {"markdown_links", "mermaid_legends"} <= rules
    assert all(
        not item["automatic"]
        for item in report["findings"]
        if item["rule"] in {"markdown_links", "mermaid_legends"}
    )


def test_reject_checkout_that_does_not_exist(tmp_path: Path) -> None:
    """A missing directory is not a successful empty assessment."""
    with pytest.raises(ValueError, match="Checkout does not exist"):
        assess(tmp_path / "missing")


def test_missing_source_root_is_reported(tmp_path: Path) -> None:
    """An incomplete Doxygen profile cannot pass by skipping all files."""
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\ndoxygen_root = "missing"\n'
    )
    report = assess(tmp_path)
    assert any(item["rule"] == "module_root" for item in report["findings"])


def test_line_shift_preserves_semantic_findings(tmp_path: Path) -> None:
    """A preceding multiline correction cannot hide a missing parameter."""
    source = tmp_path / "api"
    source.mkdir()
    (source / "example.py").write_text(
        '"""Public API."""\n'
        "def first() -> int:\n"
        '    """Return one."""\n'
        "    return 1\n\n"
        "def second(value: int) -> int:\n"
        '    """Return the supplied value."""\n'
        "    return value\n"
    )
    # Explicit Python discovery is necessary for a new checkout.
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'example'\n")
    report = assess(tmp_path, module_root="api", docs="docstrings")
    missing = [item for item in report["findings"] if "missing @param value" in item["detail"]]
    assert len(missing) == 1
    assert missing[0]["automatic"] is False


def test_markdown_gate_parity(tmp_path: Path) -> None:
    """Assessment reports the exact shared link diagnostics."""
    from forge_ci_engine.check_markdown_links import inspect_links

    (tmp_path / "README.md").write_text("# Example\n[Broken](absent.md)\n")
    expected, _, _, _ = inspect_links(tmp_path)
    report = assess(tmp_path)
    assert [
        item["detail"] for item in report["findings"] if item["rule"] == "markdown_links"
    ] == expected


def test_native_doxygen_config_required(tmp_path: Path) -> None:
    """Native source roots alone cannot certify Doxygen contract enforcement."""
    (tmp_path / "forge-ci.toml").write_text(
        'language = "cpp"\n[native]\nsource_roots = ["native"]\n',
        encoding="utf-8",
    )
    report = assess(tmp_path)
    assert any(item["rule"] == "native_docs" for item in report["findings"])


def test_native_doxygen_path_must_exist(tmp_path: Path) -> None:
    """A configured but missing native Doxyfile is a compliance violation."""
    (tmp_path / "forge-ci.toml").write_text(
        'language = "mixed"\n'
        '[native]\nsource_roots = ["native"]\n'
        '[native.documentation]\nconfig = "Doxyfile"\n',
        encoding="utf-8",
    )
    report = assess(tmp_path)
    assert any(
        item["rule"] == "native_docs" and "Invalid Doxygen config" in item["detail"]
        for item in report["findings"]
    )
