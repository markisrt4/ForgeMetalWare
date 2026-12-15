"""Verify structured audit reports retain only sanitized records."""

import json

from forge_audit.report import Record, render_registry, render_report


def test_json_report() -> None:
    """JSON consumers receive findings and summary."""
    record = Record(3, "private_identity", "high", "[redacted]")
    report = json.loads(render_report([record], 0, None, "json"))
    assert report["summary"]["findings"] == 1
    assert report["results"][0]["file"] == "[redacted]"


def test_sarif_report() -> None:
    """SARIF results include severity and sanitized locations."""
    record = Record(3, "private_identity", "high", "[redacted]")
    report = json.loads(render_report([record], 0, None, "sarif"))
    assert report["version"] == "2.1.0"
    result = report["runs"][0]["results"][0]
    assert result["level"] == "error"
    assert result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == (
        "%5Bredacted%5D"
    )


def test_jsonl_summary() -> None:
    """An empty scan still emits its summary."""
    assert json.loads(render_report([], 2, None, "jsonl"))["skipped"] == 2


def test_registry_json() -> None:
    """Incomplete repositories propagate status without invalid JSON."""
    reports = [
        ("alpha", 0, render_report([], 0, None, "json")),
        ("beta", 2, render_report([], 1, None, "json")),
    ]
    result = json.loads(render_registry(reports, "json"))
    assert result["status"] == 2
    assert result["repositories"][1]["repository"] == "beta"
    assert result["repositories"][1]["summary"]["skipped"] == 1


def test_registry_sarif() -> None:
    """Each repository has its own attributed SARIF run."""
    report = render_report([], 0, None, "sarif")
    result = json.loads(render_registry([("alpha", 0, report)], "sarif"))
    assert result["runs"][0]["properties"]["repository"] == "alpha"


def test_registry_jsonl() -> None:
    """Every JSONL entry carries its repository and status."""
    report = render_report([], 1, None, "jsonl")
    result = json.loads(render_registry([("beta", 2, report)], "jsonl"))
    assert result["repository"] == "beta"
    assert result["status"] == 2
