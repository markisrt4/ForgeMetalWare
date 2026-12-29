"""Exercise native analysis and CTest stages."""

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci.native_build import build
from forge_ci.native_quality import analyze
from forge_ci.native_quality import test_native as run_native_tests


def test_analysis_selection(tmp_path: Path) -> None:
    target = tmp_path / "build/forge-ci"
    target.mkdir(parents=True)
    source = tmp_path / "main.cpp"
    (target / "compile_commands.json").write_text(
        json.dumps([{"directory": str(tmp_path), "file": "main.cpp"}])
    )
    with (
        patch(
            "forge_ci.native_quality.sources",
            return_value=[source, tmp_path / "unused.cpp"],
        ),
        patch("forge_ci.native_quality.platform_tool", return_value="/bin/clang-tidy"),
        patch("forge_ci.native_quality.subprocess.run") as run,
    ):
        run.return_value.returncode = 0
        assert analyze(tmp_path, ["src"], {}) == 0
        assert run.call_count == 1
        assert run.call_args.args[0][-1] == str(source)


def test_missing_database(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="compile_commands"):
        analyze(tmp_path, ["src"], {})


def test_missing_ctest_configuration(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="CTest"):
        run_native_tests(tmp_path, {})


@pytest.fixture(scope="module")
def native_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Compile one immutable program for both CTest outcomes and analysis."""
    tmp_path = tmp_path_factory.mktemp("native")
    if not all(shutil.which(tool) for tool in ("cmake", "make", "cc")):
        pytest.skip("Native build tools unavailable")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/main.c").write_text(
        '#include <stdlib.h>\nint main(void) { return getenv("FORGE_CASE_FAIL") != NULL; }\n'
    )
    (tmp_path / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.24)\n"
        "project(example LANGUAGES C)\n"
        "enable_testing()\n"
        "add_executable(example src/main.c)\n"
        "add_test(NAME example COMMAND example)\n"
    )
    subprocess.run(["git", "add", "src/main.c"], cwd=tmp_path, check=True)
    assert build(tmp_path, {}) == 0
    return tmp_path


@pytest.mark.parametrize("exit_code", [0, 1])
def test_real_ctest(
    native_project: Path, exit_code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not shutil.which("ctest"):
        pytest.skip("CTest unavailable")
    if exit_code:
        monkeypatch.setenv("FORGE_CASE_FAIL", "1")
    else:
        monkeypatch.delenv("FORGE_CASE_FAIL", raising=False)
    assert (run_native_tests(native_project, {}) == 0) is (exit_code == 0)
    assert (native_project / "build/forge-ci/forge-ci-tests.xml").is_file()


def test_real_analysis(native_project: Path) -> None:
    if not shutil.which("clang-tidy"):
        pytest.skip("Native analysis tools unavailable")
    assert analyze(native_project, ["src"], {}) == 0


def test_parallel_failures_are_ordered(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "build/forge-ci"
    target.mkdir(parents=True)
    files = [tmp_path / name for name in ("b.c", "a.c", "c.c")]
    (target / "compile_commands.json").write_text(
        json.dumps([{"directory": str(tmp_path), "file": p.name} for p in files])
    )
    with (
        patch("forge_ci.native_quality.sources", return_value=files),
        patch("forge_ci.native_quality.platform_tool", return_value="clang-tidy"),
        patch("forge_ci.native_quality.native_workers", return_value=2),
        patch("forge_ci.native_quality.run_logged") as runner,
    ):
        runner.return_value = subprocess.CompletedProcess([], 1, b"error")
        assert analyze(tmp_path, [], {}) == 1
        assert runner.call_count == 3
    log = capsys.readouterr().out
    assert log.index("a.c") < log.index("b.c") < log.index("c.c")


def test_cancelled_analysis_stops_queue_and_discards_successes(tmp_path: Path) -> None:
    target = tmp_path / "build/forge-ci"
    target.mkdir(parents=True)
    files = [tmp_path / name for name in ("a.c", "b.c", "c.c")]
    (target / "compile_commands.json").write_text(
        json.dumps([{"directory": str(tmp_path), "file": p.name} for p in files])
    )
    with (
        patch("forge_ci.native_quality.sources", return_value=files),
        patch("forge_ci.native_quality.platform_tool", return_value="clang-tidy"),
        patch("forge_ci.native_quality.native_workers", return_value=1),
        patch("forge_ci.native_quality.tidy_key", side_effect=["a", "b", "c"]),
        patch("forge_ci.native_quality.run_logged") as runner,
    ):
        runner.side_effect = [
            subprocess.CompletedProcess([], 0, b""),
            subprocess.CompletedProcess([], 130, b""),
        ]
        assert analyze(tmp_path, [], {}, smart=True) == 130
        assert runner.call_count == 2
        assert not (target / ".forge-tidy").exists()


def test_analysis_rechecks_inputs_before_writing_cache(tmp_path: Path) -> None:
    target = tmp_path / "build/forge-ci"
    target.mkdir(parents=True)
    source = tmp_path / "main.c"
    (target / "compile_commands.json").write_text(
        json.dumps([{"directory": str(tmp_path), "file": source.name}])
    )
    with (
        patch("forge_ci.native_quality.sources", return_value=[source]),
        patch("forge_ci.native_quality.platform_tool", return_value="clang-tidy"),
        patch("forge_ci.native_quality.native_workers", return_value=1),
        patch("forge_ci.native_quality.tidy_key", side_effect=["before", "after"]) as key,
        patch("forge_ci.native_quality.run_logged") as runner,
    ):
        runner.return_value = subprocess.CompletedProcess([], 0, b"")
        assert analyze(tmp_path, [], {}, smart=True) == 0
        before, after = key.call_args_list
        assert before.args[3] is not after.args[3]
        assert not (target / ".forge-tidy").exists()
