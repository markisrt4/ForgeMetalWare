"""Shared TechForge terminal palette and semantic Rich styles."""

from collections.abc import Iterable

FORGE_BLUE = "#0A6DFF"
ACCENT_DARK = "#153D77"
HOTMETAL = "#F5B841"
HOTMETAL_LIGHT = "#FFC65A"
HOTMETAL_DEEP = "#DFA12C"
TEXT = "#DFE6F0"
SUBTEXT = "#AAB4C7"
TERMINAL_BLUE = "#4DB8FF"
TERMINAL_YELLOW = "#FFEA70"
TERMINAL_GREEN = "#00FF66"
ERROR_RED = "#FF5555"

TITLE = f"bold {FORGE_BLUE}"
BORDER = FORGE_BLUE
PRIMARY = f"bold {HOTMETAL}"
PUBLISHED = f"bold {TERMINAL_BLUE}"
NAVIGATION = TERMINAL_BLUE
MENU_NUMBER = f"bold {TERMINAL_BLUE}"
SELECTED = f"reverse {TERMINAL_BLUE}"
BODY = TEXT
SECONDARY = SUBTEXT
BRANCH = TERMINAL_YELLOW
WARNING = TERMINAL_YELLOW
SUCCESS = TERMINAL_GREEN
PROMPT = f"bold {TERMINAL_GREEN}"
ERROR = ERROR_RED


STATUS_STYLES = {
    "PASS": SUCCESS,
    "CACHED PASS": SUCCESS,
    "FAIL": f"bold {ERROR}",
    "CANCELLED": f"bold {WARNING}",
    "WARN": WARNING,
    "RUN": PRIMARY,
    "WAIT": SECONDARY,
    "SKIP": SECONDARY,
    "NOT EVALUATED": SECONDARY,
}


def completed_count(states: Iterable[str]) -> int:
    """Count terminal states consistently across CI and release displays."""
    return sum(state in STATUS_STYLES and state not in {"WAIT", "RUN"} for state in states)


def progress_label(completed: int, total: int) -> str:
    """Format observed progress without inventing a percentage for unknown totals."""
    if total <= 0:
        return f"{completed} completed"
    return f"{completed}/{total} ({100 * completed // total}%)"
