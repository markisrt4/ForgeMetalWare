"""Test centralized action version policy."""

from pathlib import Path

from development.action_policy import violations


def test_action_versions(tmp_path: Path) -> None:
    """Reject unapproved versions in composite actions."""
    (tmp_path / "action-versions.toml").write_text(
        '[actions]\n"actions/checkout" = ["v6"]\n', encoding="utf-8"
    )
    action = tmp_path / ".github/actions/example/action.yml"
    action.parent.mkdir(parents=True)
    action.write_text("steps:\n  - uses: actions/checkout@v6\n", encoding="utf-8")
    assert violations(tmp_path) == []
    action.write_text("steps:\n  - uses: actions/checkout@v5\n", encoding="utf-8")
    assert violations(tmp_path) == [".github/actions/example/action.yml: actions/checkout@v5"]
