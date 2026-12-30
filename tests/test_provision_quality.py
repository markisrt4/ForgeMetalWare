"""Guard shared provisioning modes and downstream validation contracts."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / ".github"


def test_provisioning_defaults_to_full_project():
    """Install project dependencies before checking their revisions."""
    action = (ROOT / "actions/provision-quality/action.yml").read_text()
    assert "default: 'true'" in action
    assert action.index("hosted_setup(Path.cwd()") < action.index('str(verifier), "check"')
    assert "pip install -e" not in action
    assert action.index("bootstrap_quality.sh") < action.index("hosted_setup(Path.cwd()")


def test_tool_only_provisioning_skips_project_verification():
    """Do not require project dependencies in a tool-only environment."""
    action = (ROOT / "actions/provision-quality/action.yml").read_text()
    assert action.count("if: inputs.install-project == 'true'") == 2
    assert (
        "Provision consumer and verify dependency revisions\n      if: inputs.install-project == 'true'"
        in action
    )


@pytest.mark.parametrize("name", ["build", "types", "unit", "specialized"])
def test_consumer_jobs_use_full_provisioning(name):
    """Every consumer validation job requires project dependencies."""
    workflow = (ROOT / f"workflows/{name}-validation.yml").read_text()
    assert "uses: ./.github/actions/provision-quality" in workflow
    assert "install-project: 'false'" not in workflow


@pytest.mark.parametrize(
    ("manifest", "selected", "omitted"),
    [
        (
            (
                '[project]\nname = "example"\nversion = "0.1.0"\n'
                '[project.optional-dependencies]\ndev = ["pytest"]\n'
                'quality = ["ruff"]\n'
            ),
            "dev,quality",
            False,
        ),
        (
            "[tool.ruff]\nline-length = 100\n",
            "",
            True,
        ),
        (
            (
                '[project]\nname = "example"\nversion = "0.1.0"\n'
                '[project.optional-dependencies]\ndev = ["pytest"]\n'
            ),
            "dev",
            True,
        ),
    ],
)
def test_custom_setup_selects_only_declared_extras(
    tmp_path, manifest, selected, omitted, capsys, monkeypatch
):
    """Custom requirements-based installers cannot invent PEP 621 extras."""
    from unittest.mock import Mock

    from forge_ci import consumer

    registry = tmp_path / "repositories.toml"
    registry.write_text(
        'schema_version=1\n[repositories.example]\nquality_setup="ci/setup_quality_env.sh"\n'
    )
    (tmp_path / "forge-ci.toml").write_text('language="python"\n')
    (tmp_path / "pyproject.toml").write_text(manifest)
    setup = Mock()
    monkeypatch.setattr(consumer, "_provision", setup)
    extras = consumer.hosted_setup(tmp_path, registry, "example")
    assert ",".join(extras) == selected
    assert ("not declared" in capsys.readouterr().err) is omitted
    setup.assert_not_called()


def test_custom_setup_selects_extras_after_installation():
    """Preserve full project provisioning and strict checks for declared extras."""
    action = (ROOT / "actions/provision-quality/action.yml").read_text()
    assert action.index('bash "$setup"') < action.index("hosted_setup(Path.cwd()")
    assert "if: inputs.install-project == 'true'" in action
    assert 'str(verifier), "check"' in action


def test_redirected_provision_preserves_commands(monkeypatch, tmp_path):
    """Leave pip arguments and the inherited output streams unchanged outside a TTY."""
    import sys
    from io import StringIO
    from unittest.mock import Mock

    from forge_ci import provision

    runner = Mock()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TERMUX_VERSION", raising=False)
    monkeypatch.delenv("PREFIX", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "prefix", "/quality")
    monkeypatch.setattr(sys, "stdout", StringIO())
    monkeypatch.setattr(sys, "argv", ["provision", "--", "-e", ".[test]"])
    monkeypatch.setattr(provision.subprocess, "run", runner)
    assert provision.main() == 0
    assert [call.args[0] for call in runner.call_args_list] == [
        [
            sys.executable,
            "-m",
            "pip",
            "--isolated",
            "--disable-pip-version-check",
            "install",
            "-e",
            ".[test]",
        ],
        [sys.executable, "-I", "-m", "forge_ci.dependencies"],
        [sys.executable, "-I", "-m", "forge_ci.verify_tools"],
    ]
    assert all(set(call.kwargs) == {"env", "check"} for call in runner.call_args_list)


def test_interactive_provision_failure_retains_log(monkeypatch, tmp_path, capsys):
    """Surface the compiler error even after it scrolls out of the recent output."""
    import subprocess
    import sys
    import tempfile
    from unittest.mock import Mock

    from forge_ci import provision
    from forge_core import live_report, process_control

    renderer = live_report.LiveReport(plain=True, provisioning=True)
    renderer.live = Mock()
    monkeypatch.setattr(live_report, "LiveReport", lambda **kwargs: renderer)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TERMUX_VERSION", raising=False)
    monkeypatch.delenv("PREFIX", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "prefix", "/quality")
    monkeypatch.setattr(sys, "argv", ["provision", "--", "native"])
    payload = b"Building wheel for native\nmain.c: fatal error: sdk.h\n" + b"x\n" * 1000

    def fail(command, *, stdout, **kwargs):
        stdout.write(payload)
        stdout.flush()
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(process_control, "run_owned", fail)
    assert provision.main() == 1
    error = capsys.readouterr().err
    assert "fatal error: sdk.h" in error
    assert "Stage: pip" in error and "exit code 1" in error
    assert "x\nx" in error
    (log,) = tmp_path.glob("forge-provision-*.log")
    assert str(log) in error
    assert log.read_bytes().endswith(payload)
    assert renderer.live is None


def test_cancel_provision_reaps_child_and_keeps_shutdown_output(monkeypatch, tmp_path, capsys):
    """Drain the log follower and close the dashboard before reporting interruption."""
    import subprocess
    import sys
    import tempfile
    from unittest.mock import MagicMock

    from forge_ci import provision
    from forge_core import live_report, process_control

    renderer = live_report.LiveReport(plain=True, provisioning=True)
    live = renderer.live = MagicMock()
    monkeypatch.setattr(live_report, "LiveReport", lambda **kwargs: renderer)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(sys, "prefix", "/quality")
    monkeypatch.setattr(sys, "argv", ["provision", "--", "native"])
    child = MagicMock()
    child.__enter__.return_value = child
    child.communicate.side_effect = KeyboardInterrupt
    spawn = MagicMock(return_value=child)
    monkeypatch.setattr(subprocess, "Popen", spawn)

    def cancel(process):
        assert process is child and renderer.cancelling
        spawn.call_args.kwargs["stdout"].write(b"final compiler output\xff\n")
        process.wait()

    monkeypatch.setattr(process_control, "cancel_process", cancel)
    assert provision.main() == 130
    child.wait.assert_called_once_with()
    spawn.assert_called_once()
    live.stop.assert_called_once_with()
    assert renderer.events[-1].outcome == "CANCELLED"
    (log,) = tmp_path.glob("forge-provision-*.log")
    assert b"final compiler output\xff\n" in log.read_bytes()
    error = capsys.readouterr().err
    assert "cancelled" in error and str(log) in error
    assert "Traceback" not in error


def test_provision_ci_preserves_inherited_streams(monkeypatch, capsys):
    """CI with a pseudo-terminal must not open a dashboard or capture subprocess streams."""
    import sys
    from unittest.mock import Mock

    from forge_ci import provision

    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(sys, "prefix", "/quality")
    monkeypatch.setattr(sys, "argv", ["provision", "--", "native"])
    runner = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(provision.subprocess, "run", runner)
    assert provision.main() == 130
    assert set(runner.call_args.kwargs) == {"env", "check"}
    assert capsys.readouterr().err == "Provisioning cancelled by user.\n"


def test_termux_provision_preserves_native_ruff(monkeypatch, tmp_path):
    """Register native Ruff before resolving consumer dependencies."""
    import sys
    from io import StringIO
    from unittest.mock import Mock

    from forge_ci import provision

    runner = Mock()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIP_CONSTRAINT", raising=False)
    monkeypatch.setattr(sys, "platform", "android")
    monkeypatch.setattr(sys, "prefix", "/quality")
    monkeypatch.setattr(sys, "stdout", StringIO())
    monkeypatch.setattr(sys, "argv", ["provision", "--", "-e", ".[quality]"])
    monkeypatch.setattr(provision.subprocess, "run", runner)

    assert provision.main() == 0
    commands = [call.args[0] for call in runner.call_args_list]
    assert len(commands) == 5
    constraints = commands[0][-1]

    assert commands[0] == [
        sys.executable,
        "-I",
        "-m",
        "forge_ci.termux_ruff",
        constraints,
    ]
    assert commands[1] == [
        sys.executable,
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "install",
        "--only-binary=ruff",
        "-c",
        constraints,
        "-e",
        ".[quality]",
    ]
    assert commands[2] == [
        sys.executable,
        "-I",
        "-m",
        "forge_ci.termux_ruff",
        "--verify-only",
    ]
    assert commands[3] == [
        sys.executable,
        "-I",
        "-m",
        "forge_ci.dependencies",
    ]
    assert commands[4] == [
        sys.executable,
        "-I",
        "-m",
        "forge_ci.verify_tools",
    ]
    assert all(set(call.kwargs) == {"env", "check"} for call in runner.call_args_list)


def test_termux_provision_stops_before_pip_on_native_failure(
    monkeypatch,
    tmp_path,
):
    """Never invoke pip when native Ruff verification fails."""
    import subprocess
    import sys
    from io import StringIO
    from unittest.mock import Mock

    from forge_ci import provision

    runner = Mock(side_effect=subprocess.CalledProcessError(1, "native Ruff"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIP_CONSTRAINT", raising=False)
    monkeypatch.setattr(sys, "platform", "android")
    monkeypatch.setattr(sys, "prefix", "/quality")
    monkeypatch.setattr(sys, "stdout", StringIO())
    monkeypatch.setattr(sys, "argv", ["provision", "--", "-e", ".[quality]"])
    monkeypatch.setattr(provision.subprocess, "run", runner)

    assert provision.main() == 1
    runner.assert_called_once()
    assert "forge_ci.termux_ruff" in runner.call_args.args[0]


def test_termux_install_only_preserves_native_protection(monkeypatch, tmp_path):
    """Defer final checks without bypassing native protection."""
    import sys
    from io import StringIO
    from unittest.mock import Mock

    from forge_ci import provision

    runner = Mock()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIP_CONSTRAINT", raising=False)
    monkeypatch.setattr(sys, "platform", "android")
    monkeypatch.setattr(sys, "prefix", "/quality")
    monkeypatch.setattr(sys, "stdout", StringIO())
    monkeypatch.setattr(
        sys,
        "argv",
        ["provision", "--install-only", "--", "-e", ".[quality]"],
    )
    monkeypatch.setattr(provision.subprocess, "run", runner)

    assert provision.main() == 0
    commands = [call.args[0] for call in runner.call_args_list]
    assert len(commands) == 3
    assert commands[0][3] == "forge_ci.termux_ruff"
    assert "--only-binary=ruff" in commands[1]
    assert commands[2][3:] == [
        "forge_ci.termux_ruff",
        "--verify-only",
    ]
