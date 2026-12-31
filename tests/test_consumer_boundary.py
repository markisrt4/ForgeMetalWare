"""Downstream qualification boundaries without an image, network or project setup."""

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from forge_ci import native_container
from forge_ci.platform import provision
from forge_core import containers, project_provision
from forge_release import consumer_worker, registry


def test_shared_container_boundary() -> None:
    assert native_container.execution_policy is registry.execution_policy
    assert native_container.isolated_command is containers.isolated_command
    assert native_container.execute_container is containers.execute_container
    command = containers.isolated_command("podman", "consumer")
    assert {"--network=none", "--read-only", "--cap-drop=ALL", "--pull=never"} <= set(command)


def test_worker_preflight_before_environment(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    (tmp_path / "forge-ci.toml").write_text('language = "native"\n')
    with (
        patch.object(project_provision, "recover_environment") as recover,
        patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "policy")) as run,
        pytest.raises(subprocess.CalledProcessError),
    ):
        project_provision.provision(tmp_path, runtime)
    recover.assert_not_called()
    assert run.call_args.args[0] == [
        str(runtime / "bin/python"),
        "-I",
        "-m",
        "forge_ci",
        "--repo",
        str(tmp_path),
        "policy-preflight",
    ]
    assert run.call_args.kwargs["check"]


def test_legacy_preflight_before_environment(tmp_path: Path) -> None:
    (tmp_path / "forge-ci.toml").write_text('language = "mixed"\n')
    with (
        patch.object(project_provision, "recover_environment") as recover,
        patch("forge_ci.consumer_policy.preflight_policy", side_effect=ValueError) as check,
        pytest.raises(ValueError),
    ):
        provision(tmp_path, tmp_path / "runtime")
    check.assert_called_once_with(tmp_path, {"language": "mixed"})
    recover.assert_not_called()


def test_performance_only_platform() -> None:
    with (
        patch.object(consumer_worker, "import_module", side_effect=ModuleNotFoundError),
        pytest.raises(ValueError, match="graphics provisioning"),
    ):
        consumer_worker.require_graphics()


def test_graphics_probe() -> None:
    result = {
        "schema_version": 1,
        "status": "satisfied",
        "groups": {"runtime": ["mesa"], "development": ["clang"]},
        "missing": [],
    }
    probe = Mock(return_value=result)
    with patch.object(
        consumer_worker, "import_module", return_value=SimpleNamespace(provision_graphics=probe)
    ):
        consumer_worker.require_graphics()
        probe.assert_called_once_with(("runtime", "development"), install=False)
        for change in (
            {"schema_version": True},
            {"missing": ["mesa"]},
            {"groups": {}},
            {"status": "installed"},
        ):
            probe.return_value = {**result, **change}
            with pytest.raises(ValueError, match="Incomplete"):
                consumer_worker.require_graphics()


def test_incompatible_probe_is_never_called() -> None:
    def old_probe(groups: tuple[str, ...]) -> None:
        pytest.fail("Unsafe probe without explicit install control")

    with (
        patch.object(
            consumer_worker,
            "import_module",
            return_value=SimpleNamespace(provision_graphics=old_probe),
        ),
        pytest.raises(TypeError, match="install"),
    ):
        consumer_worker.require_graphics()
