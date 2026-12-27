"""Regression coverage for mandatory environment qualification."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci import environment_health
from forge_ci.environment import quality_python, verify_interpreter


@pytest.mark.parametrize("base_abi", ["abi", "different"])
def test_interpreter_abi(tmp_path: Path, base_abi: str) -> None:
    """Reject incompatible base interpreters before quality execution."""
    interpreter = quality_python(tmp_path)
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    prefix = interpreter.parent.parent
    (prefix / "pyvenv.cfg").touch()
    probe = [str(prefix), "/base", "/base/bin/python", [3, 14], "abi"]
    results = [
        subprocess.CompletedProcess([], 0, json.dumps(probe), ""),
        subprocess.CompletedProcess([], 0, json.dumps([[3, 14], base_abi]), ""),
    ]
    with patch("forge_ci.environment.subprocess.run", side_effect=results):
        if base_abi == "abi":
            verify_interpreter(interpreter)
        else:
            with pytest.raises(ValueError, match="ABI mismatch"):
                verify_interpreter(interpreter)


def test_interpreter_import_failure(tmp_path: Path) -> None:
    """Reject an interpreter that cannot import the installed engine."""
    result = subprocess.CompletedProcess([], 1, "", "ImportError")
    with (
        patch("forge_ci.environment.subprocess.run", return_value=result),
        pytest.raises(ValueError, match="imports failed"),
    ):
        verify_interpreter(quality_python(tmp_path))


def test_baseline_lifecycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Require explicit recording and reject subsequent fingerprint drift."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(environment_health, "host_readiness", lambda: 0)
    monkeypatch.setattr(environment_health, "verify_checkout_version", lambda root: 0)
    monkeypatch.setattr(environment_health, "tool_versions", dict)
    monkeypatch.setattr(environment_health, "fingerprint", lambda root, tools: "original")
    monkeypatch.setattr(sys, "argv", ["environment_health", "--require-baseline"])
    assert environment_health.main() == 1
    monkeypatch.setattr(sys, "argv", ["environment_health", "--record"])
    assert environment_health.main() == 0
    monkeypatch.setattr(sys, "argv", ["environment_health", "--require-baseline"])
    assert environment_health.main() == 0
    monkeypatch.setattr(environment_health, "fingerprint", lambda root, tools: "changed")
    assert environment_health.main() == 1
    monkeypatch.setattr(sys, "argv", ["environment_health"])
    assert environment_health.main() == 0


@pytest.mark.parametrize(
    "arguments",
    [
        ["check"],
        ["format"],
        ["fix"],
        ["fix", "--advanced", "--dry-run"],
        ["types-fix", "--", "module.py"],
        ["types-report"],
        ["test", "--cache", "preview"],
    ],
)
def test_cli_rejects_drift_before_stage_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    """A stale receipt must stop correction, testing, and cached-stage planning."""
    from forge_ci import cli, environment

    source = tmp_path / "module.py"
    source.write_bytes(b"import os\n")
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(sys, "argv", ["forge-ci", "--repo", str(tmp_path), *arguments])
    monkeypatch.setattr(environment, "selected_python", lambda root: Path(sys.executable))
    with (
        patch("forge_ci.environment.verify_interpreter") as verify,
        patch("forge_ci.environment.subprocess.call", return_value=1) as run,
        patch("forge_ci.cli.StageCache") as cache,
        patch("forge_ci.cli.fix_types") as fix,
        pytest.raises(SystemExit) as failure,
    ):
        cli.main()
    assert failure.value.code == 2
    verify.assert_called_once_with(Path(sys.executable), hosted=False)
    run.assert_called_once()
    assert run.call_args.args[0][-1] == "--require-baseline"
    cache.assert_not_called()
    fix.assert_not_called()
    assert source.read_bytes() == b"import os\n"


def test_cli_sync_tools_can_repair_unqualified_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repair must not require the evidence that repair is intended to restore."""
    from forge_ci import cli, environment

    monkeypatch.setattr(sys, "argv", ["forge-ci", "--repo", str(tmp_path), "sync-tools"])
    monkeypatch.setattr(environment, "selected_python", lambda root: Path(sys.executable))
    with (
        patch("forge_ci.environment.verify_interpreter"),
        patch("forge_ci.environment.require_baseline") as baseline,
        patch("forge_ci.verify_tools.sync_tools", return_value=0) as sync,
    ):
        assert cli.main() == 0
    baseline.assert_not_called()
    sync.assert_called_once()


def test_create_env_does_not_require_python_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The explicit creation command must work before a native policy is initialized."""
    from forge_ci import cli

    monkeypatch.setattr(sys, "argv", ["forge-ci", "--repo", str(tmp_path), "create-env"])
    interpreter = quality_python(tmp_path)
    with (
        patch("forge_ci.environment.selected_python") as select,
        patch("forge_ci.cli.provision", return_value=interpreter) as create,
    ):
        assert cli.main() == 0
    select.assert_not_called()
    create.assert_called_once_with(tmp_path)
