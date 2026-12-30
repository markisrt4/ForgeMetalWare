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
