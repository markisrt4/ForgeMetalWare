"""Regression coverage for coordinated dependency reconciliation."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pytest import CaptureFixture

from forge_ci import revisions


def test_matching_revision_still_resolves_transitive_dependencies() -> None:
    """A matching Git revision must not bypass dependency resolution."""
    target = "libmusicforge @ git+https://github.com/example/music.git@" + "a" * 40
    dep = revisions.Dependency("libmusicforge", target)
    status = revisions.Status(dep.name, "installed", result="matching")
    with (
        patch.object(
            revisions.subprocess, "run", return_value=SimpleNamespace(returncode=0)
        ) as run,
        patch.object(revisions, "inspect", return_value=status),
    ):
        assert revisions.reconcile_requirements([(dep, status)], dry_run=False)
    command = run.call_args.args[0]
    assert target in command
    assert "--no-deps" not in command


def test_dry_run_resolves_missing_revision_without_installing() -> None:
    """Preview the full resolver request even when a root is missing."""
    dep = revisions.Dependency("example", "example>=1")
    status = revisions.Status(dep.name, ">=1")
    with (
        patch.object(
            revisions.subprocess, "run", return_value=SimpleNamespace(returncode=0)
        ) as run,
        patch.object(revisions, "inspect") as inspect,
    ):
        assert revisions.reconcile_requirements([(dep, status)], dry_run=True)
    assert "--dry-run" in run.call_args.args[0]
    inspect.assert_not_called()


def test_resolver_failure_stops_verification() -> None:
    """Do not report successful reconciliation after resolver failure."""
    dep = revisions.Dependency("example", "example>=1")
    status = revisions.Status(dep.name, ">=1")
    with (
        patch.object(revisions.subprocess, "run", return_value=SimpleNamespace(returncode=1)),
        patch.object(revisions, "inspect") as inspect,
    ):
        assert not revisions.reconcile_requirements([(dep, status)], dry_run=False)
    inspect.assert_not_called()


def test_post_install_revision_mismatch_fails() -> None:
    """A successful pip exit is insufficient without provenance verification."""
    dep = revisions.Dependency("example", "example")
    status = revisions.Status(dep.name, "installed", result="revision-mismatch")
    with (
        patch.object(revisions.subprocess, "run", return_value=SimpleNamespace(returncode=0)),
        patch.object(revisions, "inspect", return_value=status),
    ):
        assert not revisions.reconcile_requirements([(dep, status)], dry_run=False)


def test_optional_missing_is_not_installed(tmp_path: Path) -> None:
    """Unselected optional roots remain absent."""
    dep = revisions.Dependency("optional", "optional", optional=True)
    status = revisions.Status(dep.name, "installed", result="optional-missing")
    with (
        patch.object(revisions, "declarations", return_value={dep.name: dep}),
        patch.object(revisions, "inspect", return_value=status),
        patch.object(revisions, "reconcile_requirements", return_value=True) as resolve,
    ):
        assert revisions.main(["sync", "--dry-run"], root=tmp_path) == 0
    resolve.assert_called_once_with([], dry_run=True, json_output=False, replace_local=False)


def test_protected_editable_blocks_resolution(tmp_path) -> None:
    """Do not replace an editable installation implicitly."""
    dep = revisions.Dependency("example", "example")
    status = revisions.Status(dep.name, "installed", result="matching", editable=True)
    with (
        patch.object(revisions, "declarations", return_value={dep.name: dep}),
        patch.object(revisions, "inspect", return_value=status),
        patch.object(revisions, "reconcile_requirements") as resolve,
    ):
        assert revisions.main(["sync"], root=tmp_path) == 1
    resolve.assert_not_called()


def test_json_dry_run(tmp_path: Path, capsys: CaptureFixture[str]) -> None:
    """Emit one JSON document and keep the interpreter banner on stderr."""
    with (
        patch.object(revisions, "declarations", return_value={}),
        patch.object(revisions, "reconcile_requirements", return_value=True),
    ):
        assert revisions.main(["sync", "--dry-run", "--json"], root=tmp_path) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["success"] is True
    assert "Python" in captured.err


def test_same_version_vcs_repair_is_targeted_and_idempotent() -> None:
    """Repair stale provenance without reinstalling unrelated packages."""
    pin, stale = "a" * 40, "b" * 40
    target = f"example[extra] @ git+https://example.invalid/library.git@{pin}"
    dep = revisions.parse_requirement(target, optional=False, extras=())
    assert dep is not None
    before = revisions.Status(
        dep.name,
        pin,
        result="revision-mismatch",
        version="0.3.0",
        revision=stale,
        provenance="git",
    )
    after = revisions.Status(
        dep.name,
        pin,
        result="matching",
        version="0.3.0",
        revision=pin,
        provenance="git",
    )
    with (
        patch.object(
            revisions.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0),
        ) as run,
        patch.object(
            revisions,
            "inspect",
            side_effect=[before, after, after, after],
        ),
    ):
        assert revisions.reconcile_requirements([(dep, before)], dry_run=False)
        assert revisions.reconcile_requirements([(dep, after)], dry_run=False)
    commands = [call.args[0] for call in run.call_args_list]
    assert len(commands) == 3
    assert "--force-reinstall" not in commands[0]
    assert "--no-deps" not in commands[0]
    assert "--force-reinstall" in commands[1]
    assert "--no-deps" in commands[1]
    assert commands[1][-1] == target
    assert "--force-reinstall" not in commands[2]


def test_vcs_repair_reports_expected_and_actual_revision(
    capsys: CaptureFixture[str],
) -> None:
    """Reject stale provenance even when pip succeeds."""
    pin, stale = "a" * 40, "b" * 40
    dep = revisions.parse_requirement(
        f"example @ git+https://example.invalid/library.git@{pin}",
        optional=False,
        extras=(),
    )
    assert dep is not None
    status = revisions.Status(
        dep.name,
        pin,
        result="revision-mismatch",
        version="0.3.0",
        revision=stale,
        provenance="git",
    )
    with (
        patch.object(
            revisions.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0),
        ),
        patch.object(revisions, "inspect", return_value=status),
    ):
        assert not revisions.reconcile_requirements([(dep, status)], dry_run=False)
    error = capsys.readouterr().err
    assert pin in error and stale in error


def test_authorized_local_archive_repair(tmp_path: Path) -> None:
    """Carry explicit replacement permission through the CLI to targeted pip repair."""
    digest = "a" * 64
    target = f"example @ https://example.invalid/example-1.0-py3-none-any.whl#sha256={digest}"
    dep = revisions.parse_requirement(target, optional=False, extras=())
    assert dep is not None
    before = revisions.Status(
        dep.name, digest, result="source-mismatch", version="1.0", provenance="local"
    )
    after = revisions.Status(
        dep.name, digest, result="matching", version="1.0", provenance="archive", revision=digest
    )
    with (
        patch.object(revisions, "declarations", return_value={dep.name: dep}),
        patch.object(revisions, "inspect", side_effect=[before, before, after, after]),
        patch.object(
            revisions.subprocess, "run", return_value=SimpleNamespace(returncode=0)
        ) as run,
    ):
        assert revisions.main(["sync", "--replace-local", dep.name], root=tmp_path) == 0
    commands = [call.args[0] for call in run.call_args_list]
    assert len(commands) == 3
    assert "--force-reinstall" not in commands[0]
    assert "--force-reinstall" in commands[1]
    assert "--no-deps" in commands[1]
    assert commands[1][-1] == target


def test_local_archive_repair_requires_authorization(tmp_path: Path) -> None:
    """Reject local replacement before invoking pip without explicit permission."""
    dep = revisions.parse_requirement(
        "example @ https://example.invalid/example-1.0-py3-none-any.whl#sha256=" + "a" * 64,
        optional=False,
        extras=(),
    )
    assert dep is not None
    before = revisions.Status(dep.name, "installed", result="source-mismatch", provenance="local")
    with (
        patch.object(revisions, "declarations", return_value={dep.name: dep}),
        patch.object(revisions, "inspect", return_value=before),
        patch.object(revisions.subprocess, "run") as run,
    ):
        assert revisions.main(["sync", dep.name], root=tmp_path) == 1
        assert (
            revisions.main(["sync", "--replace-local", "--dry-run", dep.name], root=tmp_path) == 0
        )
    run.assert_not_called()


def test_same_version_archive_repair_is_targeted_and_idempotent() -> None:
    """Repair a stale archive digest without reinstalling matching dependencies."""
    digest = "a" * 64
    target = f"example @ https://example.invalid/example-1.0-py3-none-any.whl#sha256={digest}"
    dep = revisions.parse_requirement(target, optional=False, extras=())
    assert dep is not None
    before = revisions.Status(
        dep.name,
        digest,
        result="revision-mismatch",
        version="1.0",
        revision="b" * 64,
        provenance="archive",
    )
    after = revisions.Status(
        dep.name, digest, result="matching", version="1.0", revision=digest, provenance="archive"
    )
    with (
        patch.object(
            revisions.subprocess, "run", return_value=SimpleNamespace(returncode=0)
        ) as run,
        patch.object(revisions, "inspect", side_effect=[before, after, after, after]),
    ):
        assert revisions.reconcile_requirements([(dep, before)], dry_run=False)
        assert revisions.reconcile_requirements([(dep, after)], dry_run=False)
    commands = [call.args[0] for call in run.call_args_list]
    assert len(commands) == 3
    assert "--force-reinstall" not in commands[0]
    assert "--force-reinstall" in commands[1]
    assert "--no-deps" in commands[1]
    assert commands[1][-1] == target
    assert "--force-reinstall" not in commands[2]


def test_archive_repair_rejects_unchanged_digest() -> None:
    """A successful pip exit cannot substitute for exact archive verification."""
    digest = "a" * 64
    dep = revisions.parse_requirement(
        f"example @ https://example.invalid/example-1.0-py3-none-any.whl#sha256={digest}",
        optional=False,
        extras=(),
    )
    assert dep is not None
    stale = revisions.Status(
        dep.name, digest, result="revision-mismatch", revision="b" * 64, provenance="archive"
    )
    with (
        patch.object(revisions.subprocess, "run", return_value=SimpleNamespace(returncode=0)),
        patch.object(revisions, "inspect", return_value=stale),
    ):
        assert not revisions.reconcile_requirements([(dep, stale)], dry_run=False)
