"""Keep fast documentation checks scoped while resolving links in the full tree."""

from pathlib import Path

from forge_ci.fast_quality import _docs_errors


def test_changed_files_only_with_links_to_unchanged_files(tmp_path: Path) -> None:
    (tmp_path / "forge-ci.toml").write_text(
        """
[documentation]
markdown_links = true
mermaid_legends = true
mermaid_legend_class = "forge-diagram-legend"
"""
    )
    unchanged = tmp_path / "unchanged.md"
    unchanged.write_text("# Existing heading\n\n[Broken link](absent.md)\n\n```mermaid\n")
    changed = tmp_path / "changed.md"
    changed.write_text("[Existing heading](unchanged.md#existing-heading)\n")
    assert _docs_errors(tmp_path, [changed]) == []

    changed.write_text("[Missing heading](unchanged.md#missing-heading)\n\n```mermaid\n")
    errors = _docs_errors(tmp_path, [changed])
    assert len(errors) == 2
    assert all(error.startswith("changed.md:") for error in errors)
