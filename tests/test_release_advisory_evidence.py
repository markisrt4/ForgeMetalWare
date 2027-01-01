"""Regression coverage for advisory outcomes in release evidence."""

import time
from pathlib import Path

import pytest

from forge_release.evidence import check_stages, fingerprint, release_severity, verify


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
def test_release_advisory_evidence(name: str, outcome: str, code: int, accepted: bool) -> None:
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


def test_bound_style_warnings(tmp_path: Path) -> None:
    """Require the mandatory pass and reject stale or missing severity metadata."""
    policy = release_severity(tmp_path)
    required = ["pytest", "Dependency revisions", "Tool preflight", "Environment preflight", "mypy"]
    rows: list[list[object]] = [[stage, "PASS", 0] for stage in required]
    rows.extend([["Ruff formatting", "WARN", 1], ["Ruff advisory lint", "WARN", 1]])
    stages = {"python": rows}
    data = {
        "language": "python",
        "stages": stages,
        "stage_digest": fingerprint(stages),
        "issued": time.time(),
        "state": "verified",
        "severity": policy,
    }
    expected = {"severity": policy}
    with pytest.raises(ValueError, match="Incomplete"):
        verify(data, expected)
    rows.append(["Ruff mandatory lint", "PASS", 0])
    data["stage_digest"] = fingerprint(stages)
    verify(data, expected)
    with pytest.raises(ValueError, match="severity"):
        verify(data, {"severity": dict(policy, version=2)})
    with pytest.raises(ValueError, match="severity"):
        verify(data, {"severity": dict(policy, tools={})})
    del data["severity"]
    with pytest.raises(ValueError, match="severity"):
        verify(data, expected)


def test_native_warning_boundary(tmp_path: Path) -> None:
    """Only a completed native format check may return a formatting warning."""
    rows = [["Native matrix", "PASS", 0], ["Native tests", "PASS", 0]]
    rows.append(["Native formatting", "WARN", 3])
    stages = {"native": rows}
    data = {
        "language": "cpp",
        "stages": stages,
        "stage_digest": fingerprint(stages),
        "severity": release_severity(tmp_path),
    }
    check_stages(data)
    rows[-1][-1] = 1
    data["stage_digest"] = fingerprint(stages)
    with pytest.raises(ValueError, match="Incomplete"):
        check_stages(data)


@pytest.mark.parametrize("language", ["cpp", "c", "mixed"])
@pytest.mark.parametrize(
    ("name", "outcome", "code", "accepted"),
    [
        ("Native documentation", "WARN", 3, True),
        ("Native documentation", "FAIL", 3, False),
        ("Native documentation", "WARN", 1, False),
        ("Native matrix", "WARN", 3, False),
        ("Native tests", "FAIL", 1, False),
        ("Unknown stage", "WARN", 3, False),
    ],
)
def test_native_documentation_evidence(
    tmp_path: Path, language: str, name: str, outcome: str, code: int, accepted: bool
) -> None:
    """Reconcile native advisory evidence without weakening mandatory gates."""
    required = ["Native matrix", "Native formatting", "Native tests"]
    native: list[list[object]] = [[stage, "PASS", 0] for stage in required if stage != name]
    native.append([name, outcome, code])
    stages = {"native": native}
    if language == "mixed":
        stages["python"] = [
            [stage, "PASS", 0]
            for stage in (
                "pytest",
                "Dependency revisions",
                "Tool preflight",
                "Environment preflight",
                "mypy",
                "Ruff mandatory lint",
                "Ruff formatting",
            )
        ]
        stages["python"].append(["Ruff advisory lint", "WARN", 1])
    policy = release_severity(tmp_path)
    data = {
        "language": language,
        "stages": stages,
        "stage_digest": fingerprint(stages),
        "issued": time.time(),
        "state": "verified",
        "severity": policy,
    }
    if accepted:
        verify(data, {"severity": policy})
        del data["severity"]
        with pytest.raises(ValueError, match="severity"):
            verify(data, {"severity": policy})
        with pytest.raises(ValueError, match="Incomplete"):
            check_stages(data)
    else:
        with pytest.raises(ValueError, match="Incomplete"):
            verify(data, {"severity": policy})
