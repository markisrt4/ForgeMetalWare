"""Verify explicit pin repair and read-only tool preflight."""

import subprocess
from importlib import metadata

import pytest

from forge_ci import verify_tools
from forge_ci.policy import TOOL_VERSIONS


@pytest.fixture
def toolchain(monkeypatch):
    """Simulate installed tools and record pip invocations."""
    installed = {tool: TOOL_VERSIONS[tool] for tool in verify_tools.PYTHON_TOOLS}
    installed["rich"] = "15.0.0"
    commands = []
    monkeypatch.setattr(verify_tools.sys, "prefix", "/test-quality")
    monkeypatch.setattr(verify_tools, "is_termux", lambda: False)

    def version(tool):
        if tool not in installed:
            raise metadata.PackageNotFoundError(tool)
        return installed[tool]

    def probe_or_install(command, **kwargs):
        if "pip" in command or "forge_ci.provision" in command:
            if "forge_ci.provision" in command:
                assert "--install-only" in command
                action = ["protected-install", *command[command.index("--") + 1 :]]
            else:
                action = command[command.index("pip") + 1 :]
            commands.append(action)
            for pin in action:
                if pin == "rich>=13":
                    installed["rich"] = "15.0.0"
                if "==" in pin:
                    name, expected = pin.split("==")
                    installed[name] = expected
            return subprocess.CompletedProcess(command, 0, "", "")
        if "-m" in command:
            tool = command[command.index("-m") + 1]
        else:
            tool = "ruff"
        if tool == "mypy" and "-c" in command:
            if tool not in installed:
                raise FileNotFoundError(tool)
            return subprocess.CompletedProcess(command, 0, "Success: no issues found", "")
        if tool not in installed:
            raise FileNotFoundError(tool)
        return subprocess.CompletedProcess(command, 0, f"{tool} {installed[tool]}")

    monkeypatch.setattr(metadata, "version", version)
    monkeypatch.setattr(subprocess, "run", probe_or_install)
    return installed, commands


def test_sync_installs_only_missing_or_mismatched_pins(toolchain):
    installed, commands = toolchain
    installed["ruff"] = "0.0.1"
    del installed["pytest"]
    assert verify_tools.sync_tools() == 0
    assert commands == [
        [
            "install",
            f"ruff=={TOOL_VERSIONS['ruff']}",
            f"pytest=={TOOL_VERSIONS['pytest']}",
        ],
        ["check"],
    ]
    commands.clear()
    assert verify_tools.sync_tools() == 0
    assert commands == [["check"]]


def test_preflight_is_read_only_and_prints_remediation(toolchain, monkeypatch, capsys):
    installed, commands = toolchain
    installed["mypy"] = "0.0.1"
    monkeypatch.setattr(verify_tools.sys, "argv", ["verify_tools"])
    assert verify_tools.main() == 1
    assert not commands
    diagnostic = capsys.readouterr().err
    assert f"mypy: expected {TOOL_VERSIONS['mypy']}, got mypy 0.0.1" in diagnostic
    assert "forge-ci sync-tools" in diagnostic


def test_termux_keeps_ruff_under_platform_management(toolchain, monkeypatch, capsys):
    installed, commands = toolchain
    monkeypatch.setattr(verify_tools, "is_termux", lambda: True)
    installed["ruff"] = "0.0.1"
    assert verify_tools.sync_tools() == 1
    assert not commands
    assert "pkg install ruff" in capsys.readouterr().err
    installed["ruff"] = TOOL_VERSIONS["ruff"]
    del installed["mypy"]
    assert verify_tools.sync_tools() == 0
    assert commands == [
        ["protected-install", f"mypy=={TOOL_VERSIONS['mypy']}"],
        ["check"],
    ]
    commands.clear()
    assert verify_tools.sync_tools() == 0
    assert commands == [["check"]]


def test_sync_does_not_modify_system_python(toolchain, monkeypatch, capsys):
    _, commands = toolchain
    monkeypatch.setattr(verify_tools.sys, "prefix", verify_tools.sys.base_prefix)
    assert verify_tools.sync_tools() == 1
    assert not commands
    assert "requires a quality virtual environment" in capsys.readouterr().err


def test_sync_repairs_a_broken_entry_point(toolchain, monkeypatch):
    _, commands = toolchain
    check = verify_tools.check_tool

    def check_with_broken_ruff(tool):
        if tool == "ruff" and not commands:
            return "ruff: broken entry point"
        return check(tool)

    monkeypatch.setattr(verify_tools, "check_tool", check_with_broken_ruff)
    assert verify_tools.sync_tools() == 0
    assert commands == [
        ["install", "--force-reinstall", "--no-deps", f"ruff=={TOOL_VERSIONS['ruff']}"],
        ["check"],
    ]


def test_cli_sync_runs_without_a_consumer_checkout(monkeypatch, tmp_path):
    from forge_ci import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.sys, "argv", ["forge-ci", "sync-tools"])
    monkeypatch.setattr(verify_tools, "sync_tools", lambda: 17)
    assert cli.main() == 17


def test_sync_installs_missing_rich(toolchain):
    installed, commands = toolchain
    del installed["rich"]
    assert verify_tools.sync_tools() == 0
    assert commands == [["install", "rich>=13"], ["check"]]


@pytest.mark.parametrize("version", ["0.17.6", "0.17.8", "0.17.99"])
def test_termux_ruff_patch_drift(toolchain, monkeypatch, version):
    installed, commands = toolchain
    monkeypatch.setattr(verify_tools, "is_termux", lambda: True)
    installed["ruff"] = version
    assert verify_tools.verify() == 0
    assert verify_tools.sync_tools() == 0
    assert commands == [["check"]]


@pytest.mark.parametrize("version", ["0.17.5", "0.18.0", "0.17.8rc1", "invalid"])
def test_termux_ruff_incompatible(toolchain, monkeypatch, version):
    installed, commands = toolchain
    monkeypatch.setattr(verify_tools, "is_termux", lambda: True)
    installed["ruff"] = version
    assert verify_tools.sync_tools() == 1
    assert not commands


def test_managed_ruff_patch_drift_rejected(toolchain):
    installed, commands = toolchain
    installed["ruff"] = "0.17.8"
    assert verify_tools.verify() == 1
    assert not commands


@pytest.mark.parametrize("android", [False, True])
def test_mypy_functional_parser_policy(monkeypatch, android):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        assert kwargs["timeout"] == 60
        assert kwargs["capture_output"]
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(verify_tools, "is_termux", lambda: android)
    monkeypatch.setattr(subprocess, "run", run)

    assert verify_tools.mypy_problem() is None
    assert len(commands) == 1
    command = commands[0]
    assert ("--no-native-parser" in command) == android
    assert "--strict" in command
    assert "--no-incremental" in command
    assert "-c" in command


def test_mypy_functional_internal_error(monkeypatch):
    def run(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 2, "", "INTERNAL ERROR: native parser unavailable"
        )

    monkeypatch.setattr(subprocess, "run", run)
    problem = verify_tools.mypy_problem()
    assert problem is not None
    assert "INTERNAL ERROR" in problem


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError("mypy unavailable"),
        subprocess.TimeoutExpired("mypy", 60),
    ],
)
def test_mypy_functional_subprocess_failure(monkeypatch, error):
    def run(command, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    problem = verify_tools.mypy_problem()
    assert problem is not None
    assert "functional preflight failed" in problem


def test_verify_rejects_broken_mypy_parser(toolchain, monkeypatch, capsys):
    _, commands = toolchain
    monkeypatch.setattr(
        verify_tools,
        "mypy_problem",
        lambda: "mypy functional preflight failed: INTERNAL ERROR",
    )
    assert verify_tools.verify() == 1
    assert not commands
    assert "INTERNAL ERROR" in capsys.readouterr().err


def test_verify_skips_functional_probe_on_version_failure(toolchain, monkeypatch):
    installed, commands = toolchain
    installed["mypy"] = "0.0.1"

    def unexpected_probe():
        pytest.fail("Functional probe ran despite version failure")

    monkeypatch.setattr(verify_tools, "mypy_problem", unexpected_probe)
    assert verify_tools.verify() == 1
    assert not commands


def test_termux_protects_transitive_tool_installations(toolchain, monkeypatch):
    installed, commands = toolchain
    monkeypatch.setattr(verify_tools, "is_termux", lambda: True)
    del installed["rich"]
    del installed["pytest"]

    assert verify_tools.sync_tools() == 0
    assert commands == [
        ["protected-install", f"pytest=={TOOL_VERSIONS['pytest']}", "rich>=13"],
        ["check"],
    ]


def test_termux_provision_failure_has_no_unprotected_fallback(toolchain, monkeypatch, capsys):
    installed, _ = toolchain
    monkeypatch.setattr(verify_tools, "is_termux", lambda: True)
    del installed["mypy"]
    original = subprocess.run
    attempts = []

    def run(command, **kwargs):
        if "forge_ci.provision" in command:
            attempts.append(command)
            raise subprocess.CalledProcessError(1, command)
        if "pip" in command:
            pytest.fail("Unexpected unprotected pip fallback")
        return original(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)

    assert verify_tools.sync_tools() == 1
    assert len(attempts) == 1
    assert "Tool synchronization failed" in capsys.readouterr().err


def test_setup_sync_defers_dependency_validation(toolchain, monkeypatch):
    installed, commands = toolchain
    del installed["mypy"]

    assert verify_tools.sync_tools(check_environment=False) == 0
    assert commands == [
        ["install", f"mypy=={TOOL_VERSIONS['mypy']}"],
    ]

    commands.clear()
    assert verify_tools.sync_tools(check_environment=False) == 0
    assert not commands

    assert verify_tools.sync_tools() == 0
    assert commands == [["check"]]


def test_internal_setup_sync_dispatch(monkeypatch):
    calls = []

    def sync(*, check_environment=True):
        calls.append(check_environment)
        return 0

    monkeypatch.setattr(verify_tools, "sync_tools", sync)
    monkeypatch.setattr(
        verify_tools.sys,
        "argv",
        ["verify_tools", "--sync-for-setup"],
    )
    assert verify_tools.main() == 0
    assert calls == [False]
