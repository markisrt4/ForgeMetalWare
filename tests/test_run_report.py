"""Regression coverage for centralized validation reports."""

import json

from forge_ci import run_report


def test_redaction(monkeypatch):
    monkeypatch.setenv("EXAMPLE_TOKEN", "private-value-123")
    result = run_report.sanitize("private-value-123 Bearer abc123 https://user:pass@example.com")
    assert "private-value-123" not in result
    assert "abc123" not in result
    assert "user:pass" not in result


def test_deduplication_and_root_cause(monkeypatch, tmp_path):
    jobs = [
        {"name": name, "conclusion": "failure", "databaseId": index}
        for index, name in enumerate(["gate", "types (3.11)", "types (3.12)"])
    ]
    run = {
        "jobs": jobs,
        "status": "completed",
        "conclusion": "failure",
        "displayTitle": "Validation",
        "url": "https://github.com/example/repo/actions/runs/1",
    }

    def fake_gh(*args):
        if args[:2] == ("run", "view") and "--job" not in args:
            return json.dumps(run)
        if "--job" in args:
            assert args[args.index("--job") + 1] != "0"
            return "types\tValidate\tmodule.py:1: error: Invalid type"
        assert not args[1].endswith("/0/logs")
        return "module.py:1: error: Invalid type"

    monkeypatch.setattr(run_report, "gh", fake_gh)
    metadata, errors = run_report.collect("example/repo", 1)
    diagnostic = next(e for e in errors if "Invalid type" in e["message"])
    assert diagnostic["jobs"] == ["types (3.11)", "types (3.12)"]
    result = run_report.write_report(tmp_path, metadata, errors)
    assert "Result: failure" in result
    assert (tmp_path / "errors.json").is_file()
    assert (tmp_path / "summary.md").is_file()


def test_lifecycle_does_not_turn_superseded_into_success():
    run = {"conclusion": "failure", "jobs": []}
    errors = [{"message": "##[notice]Lifecycle: superseded (branch moved)"}]
    assert run_report.lifecycle(run, errors) == "superseded"
    assert run["conclusion"] == "failure"
    assert run_report.lifecycle(run, []) == "validation_failed"
    run["jobs"] = [{"conclusion": "timed_out"}]
    assert run_report.lifecycle(run, []) == "infrastructure_timeout"
    run["conclusion"] = "cancelled"
    assert run_report.lifecycle(run, []) == "cancelled"
    run["conclusion"] = "success"
    assert run_report.lifecycle(run, []) == "validated"
