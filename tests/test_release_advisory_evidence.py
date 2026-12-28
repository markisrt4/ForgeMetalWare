"""Regression coverage for advisory outcomes in release evidence."""

import pytest

from forge_release.evidence import check_stages, fingerprint


@pytest.mark.parametrize(
    ("name", "outcome", "code", "accepted"),
    [
        ("Ruff advisory lint", "WARN", 1, True),
        ("Module size", "WARN", 3, True),
        ("Module size", "FAIL", 3, False),
        ("Module size", "WARN", 2, False),
        ("Ruff mandatory lint", "WARN", 1, False),
        ("pytest", "WARN", 1, False),
        ("mypy", "FAIL", 1, False),
        ("Unknown stage", "WARN", 1, False),
        ("Module size", "SKIP", 0, False),
    ],
)
def test_release_advisory_evidence(
    name: str, outcome: str, code: int, accepted: bool
) -> None:
    """Keep mandatory gates strict while retaining legitimate advisory results."""
    required = ["pytest", "Dependency revisions", "Tool preflight", "Environment preflight", "mypy"]
    rows = [[stage, "PASS", 0] for stage in required if stage != name]
    rows.append([name, outcome, code])
    stages = {"python": rows}
    data = {"language": "python", "stages": stages, "stage_digest": fingerprint(stages)}
    if accepted:
        check_stages(data)
    else:
        with pytest.raises(ValueError, match="Incomplete or unsuccessful"):
            check_stages(data)
