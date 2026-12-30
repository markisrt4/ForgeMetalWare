"""Regression tests for the shared Python command adapter."""

import os
import subprocess
import sys
import tomllib
from pathlib import Path

from pytest import MonkeyPatch, mark, raises
from quality_helpers import qualified_command

from forge_ci import dependencies
from forge_ci.cli import commands, main
from forge_ci.policy import missing_stages
from forge_ci.registry import permits
from forge_ci.test_discovery import discover


def test_validation_is_read_only() -> None:
    assert commands("validate", android=False) == [
        ["ruff", "check", "."],
        ["ruff", "format", "--check", "."],
        [sys.executable, "-m", "mypy", "--no-incremental"],
        [sys.executable, "-m", "pytest"],
    ]


def test_safe_fixes() -> None:
    assert commands("fix", android=False) == [
        ["ruff", "check", "--fix", "--no-unsafe-fixes", "."],
        ["ruff", "format", "."],
    ]


def test_android_typing() -> None:
    assert commands("types", android=True)[0][-1] == "--no-native-parser"


def test_installed_documentation_engine(tmp_path: Path) -> None:
    source = tmp_path / "src"
    source.mkdir()
    module = source / "example.py"
    module.write_text('"""! @brief Example module."""\n', encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\ndoxygen_root = "src"\n',
        encoding="utf-8",
    )
    command = qualified_command(tmp_path, "docs")
    assert subprocess.run(command, check=False).returncode == 0
    module.write_text("def undocumented() -> None:\n    pass\n", encoding="utf-8")
    assert subprocess.run(command, check=False).returncode == 0
    config = tmp_path / "forge-ci.toml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + '\n[severity]\ndocumentation = "error"\nannotations = "error"\n',
        encoding="utf-8",
    )
    assert subprocess.run(command, check=False).returncode == 1


def test_init_preserves_existing_configuration(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    command = qualified_command(tmp_path, "init")
    assert subprocess.run(command, check=False).returncode == 0
    config = tmp_path / "forge-ci.toml"
    original = config.read_bytes()
    settings = tomllib.loads(original.decode())
    assert settings["language"] == "python"
    assert settings["policy_version"] == 1
    assert not missing_stages(settings["quality"]["stages"])
    assert subprocess.run(command, check=False).returncode != 0
    assert subprocess.run([*command, "--update"], check=False).returncode == 0
    assert config.read_bytes() == original


def test_registry_activation_is_exact(tmp_path: Path) -> None:
    registry = tmp_path / "repositories.toml"
    registry.write_text(
        "schema_version = 1\n"
        '[repositories.pilot]\nenabled = true\nbranches = ["feature/pilot"]\n'
        "[repositories.other]\nenabled = false\n",
        encoding="utf-8",
    )
    assert permits(registry, "pilot", "feature/pilot")
    assert not permits(registry, "pilot", "main")
    assert not permits(registry, "pilot", "feature/pilot-extra")
    assert not permits(registry, "other", "feature/pilot")
    assert not permits(registry, "unknown", "feature/pilot")


def test_targeted_pytest_and_environment(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n',
        encoding="utf-8",
    )
    (tmp_path / "test_probe.py").write_text(
        "import os\n"
        "def test_selected():\n"
        "    assert 'PYTHONPATH' not in os.environ\n"
        "    assert 'PYTHONHOME' not in os.environ\n"
        "    assert os.environ['PYTHONNOUSERSITE'] == '1'\n"
        "def test_excluded():\n"
        "    assert False\n",
        encoding="utf-8",
    )
    command = qualified_command(tmp_path, "test", "--", "test_probe.py", "-k", "selected")
    assert subprocess.run(command, check=False).returncode == 0


def test_ruff_options_cannot_override_policy(tmp_path: Path) -> None:
    command = qualified_command(tmp_path, "fix", "--", "--unsafe-fixes")
    assert subprocess.run(command, check=False).returncode == 2


def test_doxygen_generation_requires_exact_version(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "Doxyfile").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n'
        "[documentation]\ndoxygen_generate = true\n"
        'doxygen_version = "1.15.0"\n',
        encoding="utf-8",
    )
    generator = tmp_path / "doxygen"
    generator.write_text(
        '#!/bin/sh\nif [ "$1" = "--version" ]; then\n'
        "    echo 1.14.0\nelse\n    touch generated\nfi\n",
        encoding="utf-8",
    )
    generator.chmod(0o755)
    environment = os.environ.copy()
    environment["PATH"] = f"{tmp_path}{os.pathsep}{environment['PATH']}"
    command = qualified_command(tmp_path, "docs-build")
    assert subprocess.run(command, env=environment, check=False).returncode == 1
    assert not (tmp_path / "generated").exists()
    generator.write_text(
        generator.read_text(encoding="utf-8").replace("1.14.0", "1.15.0"),
        encoding="utf-8",
    )
    assert subprocess.run(command, env=environment, check=False).returncode == 0
    assert (tmp_path / "generated").exists()


def _timeout_project(root: Path) -> None:
    """Use the checkout's event plugin even when the installed wheel predates it."""
    (root / "forge_ci").symlink_to(Path(__file__).resolve().parents[1] / "forge_ci", True)
    config = '[tool.pytest.ini_options]\ntestpaths = ["test_probe.py"]\n'
    (root / "pyproject.toml").write_text(config)


def test_timeout_and_persistent_log(tmp_path: Path) -> None:
    _timeout_project(tmp_path)
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n'
        "[testing]\ntimeout = 120\nlocal_timeout = 5\nverbose = true\n"
        "[diagnostics]\npersist_logs = true\nclipboard_on_failure = false\n",
        encoding="utf-8",
    )
    (tmp_path / "test_probe.py").write_text(
        "import time\ndef test_blocked():\n    time.sleep(60)\n",
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["XDG_STATE_HOME"] = str(tmp_path / "state")
    environment.update(CI="false", GITHUB_ACTIONS="false")
    command = qualified_command(tmp_path, "test")
    result = subprocess.run(
        command,
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        check=False,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 1
    logs = list((tmp_path / "state" / "forge-ci").glob("quality-*.log"))
    assert len(logs) == 1
    content = logs[0].read_text(encoding="utf-8")
    assert "Pytest exceeded 5 seconds" in content
    assert b"pytest timed out after 5s" in result.stdout
    assert b"Last test still in progress: test_probe.py::test_blocked" in result.stdout
    assert "-vv" in content
    assert "Stage completed: signal 9" in content


def test_hosted_timeout_does_not_stop_local_pytest(tmp_path: Path) -> None:
    _timeout_project(tmp_path)
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n[testing]\ntimeout = 1\n'
        "[diagnostics]\npersist_logs = false\nclipboard_on_failure = false\n"
    )
    (tmp_path / "test_probe.py").write_text(
        "import time\ndef test_slow_pass():\n    time.sleep(1.05)\n"
    )
    environment = {**os.environ, "CI": "false", "GITHUB_ACTIONS": "false"}

    result = subprocess.run(
        qualified_command(tmp_path, "test"),
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        check=False,
        capture_output=True,
        timeout=20,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert b"test_slow_pass" not in result.stdout
    assert b"timed out" not in result.stdout


def test_configured_size_stage(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n'
        '[quality]\nmodule_root = "src"\nmax_module_lines = 2\n'
        'stages = ["size"]\n',
        encoding="utf-8",
    )
    source = tmp_path / "src"
    source.mkdir()
    module = source / "example.py"
    module.write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
    command = qualified_command(tmp_path, "validate")
    result = subprocess.run(command, check=False, capture_output=True)
    assert result.returncode == 1
    assert b"3 lines (limit 2)" in result.stdout
    module.write_text("x = 1\ny = 2\n", encoding="utf-8")
    assert subprocess.run(command, check=False).returncode == 0


def test_policy_rejects_missing_stages(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\npolicy_version = 1\n'
        '[quality]\nstages = ["test"]\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        qualified_command(tmp_path, "validate"),
        check=False,
        capture_output=True,
    )
    assert result.returncode == 2
    assert b"mandatory validation stages" in result.stderr


def test_policy_rejects_disabled_timeout(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\npolicy_version = 1\n[testing]\ntimeout = 0\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        qualified_command(tmp_path, "validate"),
        check=False,
        capture_output=True,
    )
    assert result.returncode == 2
    assert b"standard testing and diagnostics" in result.stderr


def test_documented_module_exception(tmp_path: Path) -> None:
    (tmp_path / "example.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    exceptions = tmp_path / "exceptions.toml"
    exceptions.write_text(
        '["example.py"]\nmax_lines = 2\nreason = "Legacy module"\n',
        encoding="utf-8",
    )
    command = [
        sys.executable,
        "-m",
        "forge_ci.module_size",
        "--root",
        str(tmp_path),
        "--max-lines",
        "1",
        "--exceptions",
        str(exceptions),
    ]
    assert subprocess.run(command, check=False).returncode == 0
    (tmp_path / "example.py").write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
    assert subprocess.run(command, check=False).returncode == 1
    exceptions.write_text('["example.py"]\nmax_lines = 3\nreason = ""\n', encoding="utf-8")
    assert subprocess.run(command, check=False).returncode == 2


def test_native_dependency_exception_is_narrow(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(dependencies, "native_compatible", lambda name, version: True)
    for output, expected in (
        ("numpy 2.5.5 is not supported on this platform\n", 0),
        ("numpy 2.5.5 is not supported on this platform\nmissing dependency\n", 1),
        ("package requires another package\n", 1),
        ("", 1),
    ):
        result = subprocess.CompletedProcess([], 1, output, "")
        monkeypatch.setattr(dependencies.subprocess, "run", lambda *a, result=result, **kw: result)
        assert dependencies.main() == expected


def test_native_dependency_rejects_non_android(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(dependencies.sys, "platform", "linux")
    assert not dependencies.native_compatible("numpy", "2.5.5")


def test_read_only_check_with_fix_config(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.ruff]\nfix = true\nfix-only = true\n", encoding="utf-8"
    )
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\npolicy_version = 1\n',
        encoding="utf-8",
    )
    module = tmp_path / "example.py"
    original = b"import os\n"
    module.write_bytes(original)
    result = subprocess.run(
        qualified_command(tmp_path, "check"),
        check=False,
        capture_output=True,
    )
    assert result.returncode == 1
    assert b"F401" in result.stdout
    assert module.read_bytes() == original


def test_application_policy_preserves_common_stages() -> None:
    stages = ["check", "types", "docs", "size", "test"]
    assert missing_stages(stages) == ("build",)
    assert missing_stages(stages, application=True) == ()
    assert missing_stages(stages[:-1], application=True) == ("test",)


def test_colocated_discovery(tmp_path: Path) -> None:
    for name in (
        "a/unit_test/test_one.py",
        "a/unit_test/test_two.py",
        "b/integration_test/test_one.py",
        ".venv-quality/unit_test/test_hidden.py",
        "build/integration_test/test_hidden.py",
        "other/test_unrelated.py",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_example(): pass\n", encoding="utf-8")
    assert discover(tmp_path) == ["a/unit_test", "b/integration_test"]


def test_colocated_cli_runs_both_categories(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n[testing]\ndiscovery = "colocated"\n',
        encoding="utf-8",
    )
    for name in ("unit_test", "integration_test"):
        suite = tmp_path / name
        suite.mkdir()
        (suite / f"test_{name}.py").write_text(
            "def test_example():\n    assert True\n", encoding="utf-8"
        )
    command = qualified_command(tmp_path, "test")
    result = subprocess.run(command, check=False, capture_output=True)
    assert result.returncode == 0
    assert b"2 passed" in result.stdout
    (tmp_path / "integration_test" / "test_integration_test.py").write_text(
        "def test_example():\n    assert False\n", encoding="utf-8"
    )
    assert subprocess.run(command, check=False).returncode == 1


def test_architecture_extension_failure_propagates(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n'
        '[quality]\narchitecture_checks = [["ci/probe.py", "--check"]]\n',
        encoding="utf-8",
    )
    ci = tmp_path / "ci"
    ci.mkdir()
    probe = ci / "probe.py"
    probe.write_text('import sys\nassert sys.argv[1:] == ["--check"]\n', encoding="utf-8")
    command = qualified_command(tmp_path, "architecture")
    assert subprocess.run(command, check=False).returncode == 0
    probe.write_text("raise SystemExit(1)\n", encoding="utf-8")
    assert subprocess.run(command, check=False).returncode == 1


def test_architecture_extension_rejects_external_script(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "probe.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n'
        '[quality]\narchitecture_checks = [["probe.py"]]\n',
        encoding="utf-8",
    )
    result = subprocess.run(
        qualified_command(tmp_path, "architecture"),
        check=False,
        capture_output=True,
    )
    assert result.returncode == 2


def test_interface_contracts(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n[documentation]\ninterface_contracts = true\n',
        encoding="utf-8",
    )
    interface = tmp_path / "example_if.py"
    interface.write_text(
        "class ExampleIf:\n"
        "    def read(self, value: int) -> int:\n"
        '        """Read a value.\n\n'
        "        @param value Input value.\n"
        "        @return Output value.\n"
        '        """\n'
        "        return value\n",
        encoding="utf-8",
    )
    command = qualified_command(tmp_path, "docs")
    assert subprocess.run(command, check=False).returncode == 0
    interface.write_text(
        interface.read_text(encoding="utf-8").replace("@param value", "Input"),
        encoding="utf-8",
    )
    assert subprocess.run(command, check=False).returncode == 0
    config = tmp_path / "forge-ci.toml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + '\n[severity]\ndocumentation = "error"\nannotations = "error"\n',
        encoding="utf-8",
    )
    assert subprocess.run(command, check=False).returncode == 1


def test_android_thread_defaults_preserve_overrides(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n', encoding="utf-8"
    )
    (tmp_path / "test_probe.py").write_text(
        "import os\n"
        "def test_threads():\n"
        "    assert os.environ['OPENBLAS_NUM_THREADS'] == '1'\n"
        "    assert os.environ['OMP_NUM_THREADS'] == '2'\n"
        "    assert os.environ['MKL_NUM_THREADS'] == '1'\n"
        "    assert os.environ['NUMEXPR_NUM_THREADS'] == '1'\n",
        encoding="utf-8",
    )
    environment = os.environ.copy()
    for variable in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        environment.pop(variable, None)
    environment["TERMUX_VERSION"] = "test"
    environment["OMP_NUM_THREADS"] = "2"
    result = subprocess.run(
        qualified_command(tmp_path, "test"),
        env=environment,
        check=False,
        capture_output=True,
    )
    assert result.returncode == 0
    assert b"Stage completed: exit 0" in result.stdout


def test_android_logs_use_temporary_directory(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n[diagnostics]\npersist_logs = true\n',
        encoding="utf-8",
    )
    (tmp_path / "test_probe.py").write_text(
        "def test_example():\n    assert True\n", encoding="utf-8"
    )
    environment = os.environ.copy()
    environment.pop("XDG_STATE_HOME", None)
    environment["TERMUX_VERSION"] = "test"
    environment["TMPDIR"] = str(tmp_path)
    result = subprocess.run(
        qualified_command(tmp_path, "test"),
        env=environment,
        check=False,
        capture_output=True,
    )
    assert result.returncode == 0
    logs = list((tmp_path / "forge-ci").glob("quality-*.log"))
    assert len(logs) == 1
    assert "Stage completed: exit 0" in logs[0].read_text(encoding="utf-8")


def test_focused_mypy_preserves_strict_policy(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.mypy]\nfiles = ["baseline.py"]\n', encoding="utf-8"
    )
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\npolicy_version = 1\n',
        encoding="utf-8",
    )
    (tmp_path / "baseline.py").write_text("value: int = 1\n", encoding="utf-8")
    candidate = tmp_path / "candidate.py"
    candidate.write_text("def untyped():\n    return 1\n", encoding="utf-8")
    command = qualified_command(tmp_path, "types")
    assert subprocess.run(command, check=False).returncode == 0
    result = subprocess.run([*command, "--", "candidate.py"], check=False, capture_output=True)
    assert result.returncode == 1
    assert b"no-untyped-def" in result.stdout
    candidate.write_text("def typed() -> int:\n    return 1\n", encoding="utf-8")
    assert subprocess.run([*command, "--", "candidate.py"], check=False).returncode == 0


def test_focused_mypy_rejects_invalid_targets(tmp_path: Path) -> None:
    command = qualified_command(tmp_path, "types", "--")
    assert subprocess.run([*command, "--no-strict"], check=False).returncode == 2
    for target in ("../", "missing.py", str(tmp_path), "@args.txt"):
        with MonkeyPatch.context() as patcher:
            patcher.setattr(sys, "argv", ["forge-ci", *command[4:], target])
            patcher.setattr(os, "environ", os.environ.copy())
            with raises(SystemExit) as error:
                main(_environment_checked=True)
            assert error.value.code == 2


def test_quality_correction_default(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n[quality]\nstages = ["check"]\n',
        encoding="utf-8",
    )
    source = tmp_path / "example.py"
    original = "value=1\n"
    source.write_text(original, encoding="utf-8")
    environment = os.environ.copy()
    environment.pop("CI", None)
    environment.pop("GITHUB_ACTIONS", None)
    command = qualified_command(tmp_path, "quality")
    result = subprocess.run([*command, "--check"], env=environment, check=False)
    assert result.returncode != 0
    assert source.read_text(encoding="utf-8") == original
    environment["CI"] = "true"
    assert subprocess.run(command, env=environment, check=False).returncode != 0
    assert source.read_text(encoding="utf-8") == original
    environment.pop("CI")
    assert subprocess.run(command, env=environment, check=False).returncode == 0
    assert source.read_text(encoding="utf-8") == "value = 1\n"
    assert subprocess.run(command, env=environment, check=False).returncode == 0
    assert source.read_text(encoding="utf-8") == "value = 1\n"


def test_quality_lint_severity() -> None:
    from forge_ci.aggregate import stage_outcome, validation_summary

    assert stage_outcome(["ruff", "check", "--fix"], 1) == "WARN"
    assert stage_outcome(["ruff", "check"], 1) == "WARN"
    assert stage_outcome(["ruff", "check", "--select", "F821"], 1) == "FAIL"
    assert stage_outcome(["ruff", "check"], 2) == "FAIL"
    assert stage_outcome(["ruff", "format"], 1) == "FAIL"
    summary = validation_summary([("Ruff advisory lint", "WARN", 0.0, 1)], 0)
    assert "Warnings: 1" in summary
    assert "PASSED WITH WARNINGS" in summary
    assert "Exit code: 0" in summary


def test_quick_omits_package_by_default(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Use a sentinel build module to distinguish scheduling from a real build."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    (tmp_path / "pyproject.toml").touch()
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version=1\nlanguage="python"\n[quality]\nstages=["check","build"]\n'
    )
    (tmp_path / "build.py").write_text('from pathlib import Path\n\nPath("built").touch()\n')
    command = qualified_command(tmp_path, "validate", "--profile", "quick", "--plain")
    result = subprocess.run(command, capture_output=True, check=False)
    assert result.returncode == 0, result.stdout
    assert b"SKIP  Package build" in result.stdout
    assert not (tmp_path / "built").exists()
    subprocess.run([*command, "--with-build"], check=True)
    assert (tmp_path / "built").is_file()


@mark.parametrize("publication", [False, True])
def test_validation_architecture_runs_once(
    tmp_path: Path, publication: bool, monkeypatch: MonkeyPatch
) -> None:
    """Keep distinct arguments and consumer hooks without launching scripts directly."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    (tmp_path / "pyproject.toml").touch()
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n'
        '[quality]\nstages = ["test"]\n'
        'architecture_checks = [["ci/probe.py"], ["ci/./probe.py"], '
        '["ci/probe.py", "--check", "two words"]]\n'
        '[consumer]\nvalidate = [["ci/probe.py"], ["python", "ci/probe.py", "hook"]]\n',
        encoding="utf-8",
    )
    script = tmp_path / "ci" / "probe.py"
    script.parent.mkdir()
    script.write_text(
        "import sys\n"
        'with open("calls", "a") as out:\n'
        "    print(sys.executable, repr(sys.argv[1:]), file=out)\n"
        'if "--check" in sys.argv:\n'
        '    raise SystemExit("inventory mismatch")\n',
        encoding="utf-8",
    )
    script.chmod(0o644)
    action = "fix" if publication else "validate"
    command = qualified_command(tmp_path, action, "--static-only", "--plain")
    if publication:
        # Exercise the shared publication plan without correcting or publishing anything.
        command[3] = (
            "from unittest.mock import Mock; from forge_ci import cli; "
            "cli.commands = lambda *args, **kwargs: []; "
            "raise SystemExit(cli.main(_publication=Mock(), _environment_checked=True))"
        )
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "inventory mismatch" in result.stdout
    assert (tmp_path / "calls").read_text().splitlines() == [
        f"{sys.executable} []",
        f"{sys.executable} ['--check', 'two words']",
        f"{sys.executable} ['hook']",
    ]
