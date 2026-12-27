"""Verify shared release branding uses valid and distinct semantic styles."""

from rich.style import Style

from forge_core import theme


def test_release_theme() -> None:
    """Published versions are informational, not successful operation statuses."""
    assert Style.parse(theme.PUBLISHED).color == Style.parse(theme.TERMINAL_BLUE).color
    assert Style.parse(theme.PRIMARY).color == Style.parse(theme.HOTMETAL).color
    assert Style.parse(theme.PUBLISHED).color != Style.parse(theme.SUCCESS).color
    for style in (theme.TITLE, theme.BORDER, theme.PROMPT, theme.ERROR, theme.SELECTED):
        assert Style.parse(style).color is not None


def test_shared_progress_accounting() -> None:
    assert theme.completed_count(["WAIT", "RUN", "PASS", "CACHED PASS", "FAIL", "SKIP"]) == 4
    assert theme.progress_label(4, 6) == "4/6 (66%)"
    assert theme.progress_label(2, 0) == "2 completed"
