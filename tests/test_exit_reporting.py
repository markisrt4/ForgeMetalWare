"""Exit semantics are contextual and never remap a child status."""

from forge_core.lifecycle import describe_exit, execution_state


def test_producer_context() -> None:
    assert describe_exit(3, [], source="documentation").state == "WARN"
    for code in (-9, 1, 2, 3, 126, 127, 137):
        child = describe_exit(code, [], source="child")
        assert child.status == code and child.state == "FAILED"
        assert child.action and child.reason == "Command failed"
    assert execution_state(0, ["WARN"]) == "PASSED WITH WARNINGS"
    assert execution_state(130, ["FAIL"]) == "CANCELLED"
    assert execution_state(2, ["WARN"]) == "FAILED"


def test_release_state_projection() -> None:
    from forge_core.lifecycle import release_outcome

    for state in ("pending", "unknown", "conflict"):
        result = release_outcome(state)
        assert result.status == 2 and result.state == state.upper()
    assert release_outcome("failed").status == 1
    assert release_outcome("verified").status == 0
    assert release_outcome(None).status == 0


def test_interactive_detail_preserves_json(monkeypatch, capsys) -> None:
    import json
    import sys

    from forge_core.diagnostics import report_exit

    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    print(json.dumps({"findings": []}))
    assert report_exit(2, "audit") == 2
    output = capsys.readouterr()
    assert json.loads(output.out) == {"findings": []}
    assert "Incomplete audit" in output.err and "Recommended action" in output.err
