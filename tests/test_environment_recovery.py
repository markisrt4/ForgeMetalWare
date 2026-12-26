"""Verify transactional project environment recovery without installing packages."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forge_ci.environment import (
    qualify_environment,
    recover_environment,
    require_baseline,
    selected_python,
)


class EnvironmentRecoveryTests(unittest.TestCase):
    """Exercise filesystem recovery and host runtime isolation."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = self.root / "quality"
        self.base = Path(sys.executable)
        self.lock = self.root / "quality.setup.lock"

    def create(self, *_args: object, **_kwargs: object) -> None:
        """Stand in for venv creation without running pip."""
        self.directory.mkdir()
        (self.directory / "pyvenv.cfg").write_text("new")
        interpreter = self.directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        interpreter.parent.mkdir()
        interpreter.touch()

    def test_missing_and_reuse(self) -> None:
        """Provision once and leave an already qualified environment in place."""
        with (
            patch("forge_ci.environment.subprocess.run", side_effect=self.create) as run,
            patch("forge_ci.environment.verify_interpreter") as verify,
        ):
            with recover_environment(self.directory, self.base) as python:
                self.assertTrue(python.is_file())
                self.assertTrue(self.lock.exists())
            with recover_environment(self.directory, self.base):
                self.assertTrue(self.lock.exists())
            run.assert_called_once()
            verify.assert_called_once_with(python)
        self.assertFalse(self.lock.exists())

    def test_incomplete_repair_is_transactional(self) -> None:
        """Restore old contents after a failed provision; replace only on success."""
        self.directory.mkdir()
        original = self.directory / "preserved"
        original.write_bytes(b"old")
        with patch("forge_ci.environment.subprocess.run", side_effect=self.create):
            with (
                self.assertRaises(subprocess.CalledProcessError),
                recover_environment(self.directory, self.base),
            ):
                self.assertFalse(original.exists())
                raise subprocess.CalledProcessError(7, ["setup"])
            self.assertEqual(original.read_bytes(), b"old")
            self.assertFalse(self.lock.exists())
            with recover_environment(self.directory, self.base):
                self.assertFalse(original.exists())
        self.assertEqual((self.directory / "pyvenv.cfg").read_text(), "new")
        self.assertFalse(self.lock.exists())

    def test_failed_first_provision_is_removed(self) -> None:
        """Do not leave a partial venv that appears reusable."""
        with patch("forge_ci.environment.subprocess.run", side_effect=self.create):
            with (
                self.assertRaisesRegex(ValueError, "setup failed"),
                recover_environment(self.directory, self.base),
            ):
                raise ValueError("setup failed")
        self.assertFalse(self.directory.exists())
        self.assertFalse(self.lock.exists())

    def test_symlink_and_existing_lock_are_preserved(self) -> None:
        """Do not replace an unrelated directory or another setup transaction."""
        other = self.root / "foreign"
        other.mkdir()
        self.directory.symlink_to(other, target_is_directory=True)
        with (
            self.assertRaisesRegex(ValueError, "Unsafe"),
            recover_environment(self.directory, self.base),
        ):
            self.fail("Unexpected provisioning")
        self.assertTrue(self.directory.is_symlink())
        self.lock.mkdir()
        with (
            self.assertRaisesRegex(ValueError, "setup is active"),
            recover_environment(self.directory, self.base),
        ):
            self.fail("Unexpected provisioning")
        self.assertTrue(self.lock.is_dir())

    def test_explicit_shared_runtime_is_never_a_project_environment(self) -> None:
        """Reject the obsolete shared-runtime fallback even if it exists."""
        self.create()
        interpreter = self.directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        with (
            patch.dict(
                "os.environ",
                {"FORGE_RUNTIME": str(self.directory), "FORGE_CI_PYTHON": str(interpreter)},
            ),
            self.assertRaisesRegex(ValueError, "shared Forge runtime"),
        ):
            selected_python(self.root)

    def test_shared_launcher_does_not_substitute_runtime(self) -> None:
        """The selected engine runs from the host but quality must use the project path."""
        from forge_ci import platform

        runtime = self.root / "runtime"
        with (
            patch("forge_ci.platform.profile", return_value={}),
            patch("forge_ci.platform.contract", return_value={}),
            patch("forge_ci.platform.snapshot", return_value={}),
            patch(
                "forge_ci.platform.resolve",
                return_value={"directory": str(runtime), "version": "0.12.4", "digest": "test"},
            ),
            patch("forge_ci.platform.project_environment", return_value=self.directory),
            patch("forge_ci.platform.os.execve") as execute,
        ):
            platform.launch("forge-ci", ["--repo", str(self.root), "check"])
            selected = execute.call_args.args[2]["FORGE_CI_PYTHON"]
            self.assertEqual(selected, str(self.directory / "bin/python"))
            self.assertNotEqual(selected, str(runtime / "bin/python"))
            with self.assertRaisesRegex(ValueError, "forge init --provision"):
                platform.launch("forge-ci", ["--repo", str(self.root), "setup"])

    def test_missing_interpreter_blocks_quality(self) -> None:
        """Do not invoke tools or create an environment as a validation side effect."""
        with (
            patch("forge_ci.environment.selected_python", return_value=None),
            patch("forge_ci.environment.subprocess.call") as run,
            self.assertRaisesRegex(ValueError, "No repository quality environment"),
        ):
            qualify_environment(self.root, "check", ["check"], hosted=False)
        run.assert_not_called()

    def test_drift_blocks_delegation(self) -> None:
        """Qualify the selected project before handing control to its engine."""
        interpreter = self.directory / "bin/python"
        with (
            patch("forge_ci.environment.selected_python", return_value=interpreter),
            patch("forge_ci.environment.verify_interpreter"),
            patch("forge_ci.environment.subprocess.call", return_value=1) as run,
            self.assertRaisesRegex(ValueError, "qualification failed"),
        ):
            qualify_environment(self.root, "fix", ["fix"], hosted=False)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][-1], "--require-baseline")

    def test_active_setup_blocks_baseline_reuse(self) -> None:
        """A valid old fingerprint is insufficient while setup holds the lock."""
        self.lock.mkdir()
        with (
            patch("forge_ci.environment.subprocess.call") as run,
            self.assertRaisesRegex(ValueError, "setup is active"),
        ):
            require_baseline(self.root, self.directory / "bin/python")
        run.assert_not_called()
