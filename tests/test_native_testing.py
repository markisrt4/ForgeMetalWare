"""Exercise opt-in dependencies, CTest discovery and native evidence boundaries."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

from forge_ci.cli_arguments import native_selection, quality_parser
from forge_ci.native_build import build
from forge_ci.native_ctest import discover, results, select
from forge_ci.native_dependencies import dependencies
from forge_ci.native_dependencies import testing_policy as policy_for
from forge_ci.native_diagnostics import _test_summary, report_tests
from forge_ci.native_incremental import selected_tests
from forge_ci.native_matrix import run
from forge_ci.native_quality import test_native as execute
from forge_core.live_progress import LiveProgress, StageEvent
from forge_core.resources import Capacity


@pytest.mark.parametrize("policy", [{}, {"gtest": "project", "gmock": True}])
def test_no_system_dependency(policy: dict[str, Any]) -> None:
    with patch("forge_ci.native_dependencies.platform_tool") as lookup:
        assert dependencies(policy_for(policy), install=True) == 0
        lookup.assert_not_called()


@pytest.mark.parametrize("policy", [{"gmock": True}, {"memory_mib": False}, {"timeout": -1}])
def test_invalid_policy(policy: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        policy_for(policy)


@pytest.mark.parametrize("termux", [True, False])
def test_provision_once(termux: bool) -> None:
    policy = {"gtest": "system", "gmock": True}
    with (
        patch("forge_ci.native_dependencies.is_termux", return_value=termux),
        patch(
            "forge_ci.native_dependencies.platform_tool",
            side_effect=lambda name: name if name != "apt-cache" else None,
        ),
        patch("forge_ci.native_dependencies.subprocess.run") as probe,
        patch("forge_ci.native_dependencies.run_logged") as install,
    ):
        install.return_value.returncode = 0
        probe.side_effect = [Mock(returncode=1)] + [Mock(returncode=0)] * 6
        for _ in range(2):
            assert dependencies(policy, install=True, hosted=not termux) == 0
        install.assert_called_once()
        command = install.call_args.args[1]
        if termux:
            assert command[:2] == ["pkg", "install"]
            assert "sudo" not in command
        else:
            assert "libgmock-dev=1.14.0-1" in command


def inventory(root: Path, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    data = {"kind": "ctestInfo", "version": {"major": 1}, "tests": entries}
    with patch("forge_ci.native_ctest.run_owned") as runner:
        runner.return_value = subprocess.CompletedProcess([], 0, json.dumps(data).encode(), b"")
        return discover(root, ["ctest"])


def entry(name: str, **properties: Any) -> dict[str, Any]:
    return {
        "name": name,
        "command": [sys.executable],
        "properties": [{"name": k, "value": v} for k, v in properties.items()],
    }


def test_discovery_and_fixture_closure(tmp_path: Path) -> None:
    case = entry("prefix.A[0]", LABELS=["unit"], DEPENDS=["before"], FIXTURES_REQUIRED=["db"])
    case["command"].append("--gtest_filter=Example.A[0]")
    tests = inventory(
        tmp_path,
        [
            case,
            entry("before"),
            entry("create", FIXTURES_SETUP=["db"]),
            entry("drop", FIXTURES_CLEANUP=["db"]),
            entry("other", DISABLED=True),
        ],
    )
    filters = {
        "name": "prefix.A[0]",
        "suite": "Example",
        "label": "unit",
        "executable": Path(sys.executable).name,
    }
    assert select(tests, filters) == {"prefix.A[0]", "create", "drop", "before"}
    assert tests[-1]["state"] == "disabled"
    with pytest.raises(ValueError, match="No CTest"):
        select(tests, {"label": "unknown"})
    with pytest.raises(ValueError, match="Empty"):
        inventory(tmp_path, [])


@pytest.mark.parametrize("profile", ["full", "release"])
@pytest.mark.parametrize("option", [["--test-name", "case"], ["--changed-tests"], ["--list-tests"]])
def test_mandatory_rejects_selection(profile: str, option: list[str]) -> None:
    parser = quality_parser()
    args = parser.parse_args(["validate", "--profile", profile, *option])
    with pytest.raises(SystemExit):
        native_selection(parser, args, False)


def test_mandatory_build_and_cancel(tmp_path: Path) -> None:
    with (
        patch("forge_ci.native_matrix.build", return_value=0) as compile_project,
        patch("forge_ci.native_matrix.analyze", return_value=0) as analysis,
        patch("forge_ci.native_matrix.test_native", return_value=130) as tests,
    ):
        assert run(tmp_path, [], [{}, {}], "validate", mandatory=True, smart=True) == 130
        analysis.assert_called_once_with(tmp_path, [], {})
        compile_project.assert_called_once_with(tmp_path, {}, clean=True)
        assert tests.call_args.kwargs["mandatory"]
        with pytest.raises(ValueError):
            run(tmp_path, [], [{}], "validate", mandatory=True, changed=True)


def test_junit_counts_and_corruption(tmp_path: Path) -> None:
    xml = tmp_path / "results.xml"
    names = {"pass", "mock", "skip", "off"}
    report = (
        '<testsuite tests="4" time="2" failures="1" skipped="1" disabled="1">'
        '<testcase name="pass" status="run" time="1"/>'
        '<testcase name="mock" status="fail" time="1"><failure message="Failed"/></testcase>'
        '<testcase name="skip" status="notrun" time="0"><skipped/></testcase>'
        '<testcase name="off" status="disabled" time="0"/></testsuite>'
    )
    xml.write_text(report)
    summary = results(xml, names, {"off"})
    assert summary["seconds"] == 2
    assert summary["testcase_seconds"] == 2
    assert all(summary[k] == 1 for k in ("passed", "failures", "skipped", "disabled"))
    for invalid in (
        report[:-2],
        report.replace("mock", "pass"),
        report.replace('time="1"', 'time="nan"'),
        report.replace('failures="1"', 'failures="0"'),
        report.replace('disabled="1"', 'disabled="0"'),
        report.replace('skipped="1"', 'skipped="2"'),
        report.replace('status="fail"', 'status="run"'),
        report.replace('status="fail"', 'status="notrun"'),
        report.replace('<failure message="Failed"/>', ""),
        report.replace("<skipped/>", ""),
        report.replace("<skipped/>", "<skipped/><failure/>"),
        report.replace('status="notrun"', 'status="run"'),
        report.replace(
            'status="disabled" time="0"/>', 'status="disabled" time="0"><skipped/></testcase>'
        ),
    ):
        xml.write_text(invalid)
        with pytest.raises(ValueError):
            results(xml, names, {"off"})


@pytest.mark.parametrize("reason", ["Failed", "Timeout", "SEGFAULT"])
def test_ctest_failure_with_zero_exit(tmp_path: Path, reason: str) -> None:
    """A valid failing report still fails the gate if the process reports success."""
    target = tmp_path / "build/forge-ci"
    target.mkdir(parents=True)
    (target / "CTestTestfile.cmake").touch()
    tests = inventory(tmp_path, [entry("case"), entry("ok")])

    def write_failure(
        runner: Any, command: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        path = Path(command[command.index("--output-junit") + 1])
        path.write_text(
            '<testsuite tests="2" failures="1" disabled="0" skipped="0" time="0">'
            '<testcase name="ok" status="run" time="0.1"/>'
            '<testcase name="case" status="fail" time="0.1">'
            f'<failure message="{reason}"/></testcase></testsuite>'
        )
        return subprocess.CompletedProcess(command, 0)

    with (
        patch("forge_ci.native_quality.platform_tool", return_value="ctest"),
        patch("forge_ci.native_ctest.discover", return_value=tests),
        patch("forge_ci.native_quality.run_logged", side_effect=write_failure),
        patch("forge_ci.native_quality.time") as clock,
        patch("forge_ci.native_diagnostics.report_tests", wraps=report_tests) as report,
    ):
        clock.monotonic.side_effect = [10.0, 10.125]
        assert execute(tmp_path, {}, mandatory=True) != 0
    # CTest truncates suite time to seconds. Parallel cases can sum to more than wall time.
    recorded = report.call_args.args[0]
    assert recorded["seconds"] == 0
    assert recorded["testcase_seconds"] == pytest.approx(0.2)
    assert recorded["wall_seconds"] == 0.125
    assert "suite=0.000s testcases=0.200s wall=0.125s" in _test_summary(recorded)
    summary = results(target / "forge-ci-tests.xml", {"case", "ok"}, set())
    assert summary["failures"] == 1
    assert summary["passed"] == 1
    assert summary["cases"][1]["outcome"] == "failures"


def test_fresh_output_and_resources(tmp_path: Path) -> None:
    target = tmp_path / "build/forge-ci"
    target.mkdir(parents=True)
    (target / "CTestTestfile.cmake").touch()
    report = target / "forge-ci-tests.xml"
    report.write_text("<testsuite/>")
    tests = inventory(tmp_path, [entry("one"), entry("two")])
    with (
        patch("forge_ci.native_quality.platform_tool", return_value="ctest"),
        patch("forge_ci.native_ctest.discover", return_value=tests),
        patch(
            "forge_ci.native_diagnostics.detect",
            return_value=Capacity(8, 8, 8, 2, 8192, 0, 0, False, False, False),
        ),
        patch("forge_ci.native_quality.run_logged") as runner,
    ):
        runner.return_value.returncode = 0
        with pytest.raises(ValueError, match="Missing fresh"):
            execute(tmp_path, {"jobs": 4, "testing": {"memory_mib": 512, "timeout": 7}})
        assert not report.exists()
        command = runner.call_args.args[1]
        assert command[command.index("--parallel") + 1] == "2"
        assert command[command.index("--timeout") + 1] == "7"
        runner.side_effect = KeyboardInterrupt
        with pytest.raises(KeyboardInterrupt):
            execute(tmp_path, {})
        tests[0]["state"] = "unavailable"
        with pytest.raises(ValueError, match="Unavailable"):
            execute(tmp_path, {})


def test_live_containment(capsys: pytest.CaptureFixture[str]) -> None:
    progress = LiveProgress(["Native matrix"], False)
    progress.events = [StageEvent("Native matrix", "RUN")]
    progress.capture_activity(b"1/3 Test #1: one ... Pas")
    progress.capture_activity(b"sed\n\x1b[2J[bold]mock failure\n")
    assert progress.native_progress == "CTest 1/3"
    assert not capsys.readouterr().out
    assert all("\x1b" not in line for line in progress.activity)


def test_incremental_freshness(tmp_path: Path) -> None:
    target = tmp_path / "build"
    api = target / ".cmake/api/v1"
    reply = api / "reply"
    reply.mkdir(parents=True)
    (api / "query").mkdir()
    source = tmp_path / "tests/case.cpp"
    source.parent.mkdir()
    source.touch()
    query = api / "query/codemodel-v2"
    query.touch()
    binary = target / "case"
    binary.touch()
    binary.chmod(0o755)
    ref = {"id": "case", "jsonFile": "target.json"}
    obj = {
        "id": "case",
        "type": "EXECUTABLE",
        "sources": [{"path": "tests/case.cpp"}],
        "artifacts": [{"path": "case"}],
    }
    model = {
        "paths": {"source": str(tmp_path), "build": str(target)},
        "configurations": [{"name": "Debug", "targets": [ref]}],
    }
    (reply / "target.json").write_text(json.dumps(obj))
    (reply / "model.json").write_text(json.dumps(model))
    index = reply / "index-1.json"
    index.write_text(json.dumps({"reply": {"codemodel-v2": {"jsonFile": "model.json"}}}))
    (target / ".forge-toolchain").touch()
    tests = inventory(tmp_path, [{**entry("case"), "command": [str(binary)]}])

    def changed(path: str, other: bytes = b"") -> list[str]:
        with patch("subprocess.check_output", side_effect=[path.encode() + b"\0", other]):
            return selected_tests(tmp_path, target, tests, "Debug", tmp_path)

    assert changed("tests/case.cpp") == ["case"]
    assert not changed("src/main.cpp")
    assert not changed("tests/case.hpp")
    assert not changed("tests/case.cpp", b"new.h\0")
    tests[0]["properties"].append({"name": "FIXTURES_REQUIRED", "value": ["db"]})
    assert not changed("tests/case.cpp")
    tests[0]["properties"].clear()
    os.utime(index, (1, 1))
    assert not changed("tests/case.cpp")


@pytest.mark.parametrize("mock", [True, False])
def test_real_google_failure(tmp_path: Path, mock: bool) -> None:
    if not all(shutil.which(name) for name in ("cmake", "ctest", "c++", "pkg-config", "make")):
        pytest.skip("C++ build tools unavailable")
    if subprocess.run(
        ["pkg-config", "--exists", "gmock" if mock else "gtest"], check=False
    ).returncode:
        pytest.skip("GoogleTest development package unavailable")
    templates = Path(__file__).parents[1] / "docs/templates/native"
    shutil.copy(templates / "ForgeTests.cmake", tmp_path)
    source = (templates / ("mock.cpp" if mock else "example.cpp")).read_text()
    (tmp_path / "case.cpp").write_text(
        source.replace("callback.Call(7)", "callback.Call(8)").replace("4, 2 + 2", "5, 2 + 2")
    )
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.24)\nproject(sample LANGUAGES CXX)\n"
        "include(CTest)\ninclude(ForgeTests.cmake)\nforge_google_tests(example case.cpp)\n"
    )
    settings = {"testing": {"gtest": "system", "gmock": mock}}
    assert build(tmp_path, settings) == 0
    assert execute(tmp_path, settings, listing=True) == 0
    assert execute(tmp_path, settings, filters={"label": "unit"}) != 0
    assert "<failure" in (tmp_path / "build/forge-ci/forge-ci-tests.xml").read_text()


@pytest.mark.parametrize("timeout", [False, True])
def test_real_ctest_schedule(tmp_path: Path, timeout: bool) -> None:
    if not all(shutil.which(name) for name in ("cmake", "ctest", "make")):
        pytest.skip("CTest toolchain unavailable")
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.24)\nproject(schedule NONE)\nenable_testing()\n"
        "add_test(NAME prepare COMMAND ${CMAKE_COMMAND} -E touch ready)\n"
        "set_tests_properties(prepare PROPERTIES FIXTURES_SETUP db)\n"
        "add_test(NAME cleanup COMMAND ${CMAKE_COMMAND} -E rm ready)\n"
        "set_tests_properties(cleanup PROPERTIES FIXTURES_CLEANUP db)\n"
        "add_test(NAME before COMMAND ${CMAKE_COMMAND} -E true)\n"
        "add_test(NAME Case.run COMMAND ${CMAKE_COMMAND} -E "
        + ("sleep 5" if timeout else "true")
        + ")\nset_tests_properties(Case.run PROPERTIES FIXTURES_REQUIRED db "
        "DEPENDS before PROCESSORS 2 RESOURCE_LOCK shared LABELS unit)\n"
        "add_test(NAME excluded COMMAND ${CMAKE_COMMAND} -E false)\n"
    )
    settings = {"testing": {"timeout": 1}}
    assert build(tmp_path, settings) == 0
    assert bool(execute(tmp_path, settings, filters={"suite": "Case"})) == timeout
    target = tmp_path / "build/forge-ci"
    assert not (target / "ready").exists()
    summary = results(
        target / "forge-ci-tests.xml", {"prepare", "cleanup", "before", "Case.run"}, set()
    )
    assert summary["failures"] == int(timeout)


def test_qualification_needs_fresh_execution() -> None:
    from forge_release.evidence import check_stages, fingerprint

    for outcome in ("SKIP", "CACHED PASS", "WARN"):
        stages = {
            "native": [
                ["Native matrix", "PASS", 0],
                ["Native formatting", "PASS", 0],
                ["Native tests", outcome, 0],
            ]
        }
        with pytest.raises(ValueError, match="unsuccessful"):
            check_stages({"language": "c", "stages": stages, "stage_digest": fingerprint(stages)})


def test_native_workload_budgets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from forge_ci import native_diagnostics as diagnostics
    from forge_ci.native_policy import parse_native_policy

    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "512")
    host = Capacity(12, 10, 8, None, 2048, 0, 0, False, False, False, True, 42000)
    monkeypatch.setattr(diagnostics, "detect", lambda: host)
    records: list[dict[str, Any]] = []
    token = diagnostics._allocations.set(records)
    try:
        assert diagnostics.native_workers({}, "build") == 3
        assert diagnostics.native_workers({}, "ctest") == 6
        config = {
            "schema_version": 1,
            "language": "cpp",
            "native": {
                "source_roots": ["."],
                "build": {"jobs": 5, "memory_mib": 768},
                "testing": {"memory_mib": 128},
            },
        }
        settings = parse_native_policy(tmp_path, config, quality_parser(), workers="7").variants[0]
        assert diagnostics.native_workers(settings, "build") == 2
        assert diagnostics.native_workers(settings, "ctest") == 5
        serial = parse_native_policy(tmp_path, config, quality_parser(), workers="1").variants[0]
        assert diagnostics.native_workers(serial, "ctest") == 1
    finally:
        diagnostics._allocations.reset(token)
    assert [row["memory_mib"] for row in records] == [512, 256, 768, 128, 128]
    assert records[2]["limiting_factors"] == ("memory",)
    assert records[3]["requested"] == 7
    assert records[3]["configured"] == records[3]["allocated"] == 5
    assert records[3]["capacity"]["available_mib"] == 2048
    assert records[3]["reserve_mib"] == 512
    assert records[4]["limiting_factors"] == ("requested",)
    assert json.loads(json.dumps(records))[0]["workload"] == "build"


def test_independent_native_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    from forge_ci import native_diagnostics as diagnostics

    host = Capacity(8, 8, 8, None, 8192, 0, 0, False, False, False)
    monkeypatch.setattr(diagnostics, "detect", lambda: host)
    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "512")
    settings = {"jobs": 2, "analysis_jobs": 3, "testing": {"jobs": 4}}
    assert diagnostics.native_workers(settings, "build") == 2
    assert diagnostics.native_workers(settings, "analysis") == 3
    assert diagnostics.native_workers(settings, "ctest") == 4


def test_native_capacity_tracks_remaining_work(monkeypatch: pytest.MonkeyPatch) -> None:
    from forge_ci import native_diagnostics as diagnostics

    monkeypatch.setenv("FORGE_MEMORY_RESERVE_MIB", "512")
    host = Capacity(12, 12, 12, None, 12800, 0, 0, False, False, False, True, 41000)
    monkeypatch.setattr(diagnostics, "detect", lambda: host)
    assert diagnostics.native_workers({}, "build") == 12
    assert diagnostics.native_workers({}, "analysis", work_items=14) == 12
    assert diagnostics.native_workers({}, "analysis", work_items=3) == 3
    assert diagnostics.native_workers({"_requested_jobs": 10}, "ctest", work_items=5) == 5
