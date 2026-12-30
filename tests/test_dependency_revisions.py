"""Exercise installed metadata and synchronization without downloads."""

import json
import os
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_ci import revisions

PIN = "a" * 40
STALE = "b" * 40
URL = "https://example.invalid/org/library.git"
REQUIREMENT = f"Example_Pkg @ git+{URL}@{PIN}"


def write_manifest(root: Path, *requirements: str) -> None:
    (root / "pyproject.toml").write_text(
        "[dependency-groups]\nforge-runtime = " + json.dumps(requirements)
    )


def installed(monkeypatch, tmp_path, direct, version="1.0"):
    info = tmp_path / "example_pkg-1.0.dist-info"
    info.mkdir(exist_ok=True)
    (info / "METADATA").write_text(f"Name: Example_Pkg\nVersion: {version}\n")
    target = info / "direct_url.json"
    if direct is None:
        target.unlink(missing_ok=True)
    else:
        target.write_text(direct if isinstance(direct, str) else json.dumps(direct))
    dist = metadata.PathDistribution(info)
    monkeypatch.setattr(metadata, "distribution", lambda _: dist)
    return dist


def git_metadata(revision=PIN, url=URL):
    return {"url": url, "vcs_info": {"vcs": "git", "commit_id": revision}}


@pytest.mark.parametrize(
    ("direct", "result"),
    [
        (git_metadata(), "matching"),
        (git_metadata(STALE), "revision-mismatch"),
        (git_metadata(url="ssh://git@example.invalid/org/library.git"), "matching"),
        (git_metadata(url="https://example.invalid/other/library"), "source-mismatch"),
        (git_metadata("main"), "invalid-metadata"),
        (None, "unverifiable"),
        ("not JSON", "invalid-metadata"),
        ([], "invalid-metadata"),
    ],
)
def test_verify_exact_revision_offline(monkeypatch, tmp_path, direct, result):
    write_manifest(tmp_path, REQUIREMENT)
    installed(monkeypatch, tmp_path, direct)
    runner = Mock(side_effect=AssertionError("Unexpected subprocess"))
    monkeypatch.setattr(revisions.subprocess, "run", runner)
    dep = revisions.declarations(tmp_path)["example-pkg"]
    status = revisions.inspect(dep)
    assert status.version == "1.0"
    assert status.location == str(tmp_path)
    assert status.result == result


def test_missing_required_and_optional_with_markers(monkeypatch, tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_text(
        "[project]\ndependencies=['example_pkg >=1', 'win-only; sys_platform == \"win32\"']\n"
        "[dependency-groups]\nforge-optional=['optional']\n"
    )
    monkeypatch.setattr(metadata, "distribution", Mock(side_effect=metadata.PackageNotFoundError))
    assert revisions.main(["check", "--json"], root=tmp_path) == 1
    result = json.loads(capsys.readouterr().out)["dependencies"]
    assert [(row["name"], row["result"]) for row in result] == [
        ("example-pkg", "missing"),
        ("optional", "optional-missing"),
    ]


def test_termux_markers_and_opt_in_extra(monkeypatch, tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        "[project]\ndependencies=['android-only; platform_system == \"Android\"']\n"
        '[project.optional-dependencies]\nquality=["tool>=2"]\n'
    )
    monkeypatch.setenv("TERMUX_VERSION", "0.118")
    assert set(revisions.declarations(tmp_path)) == {"android-only"}
    assert set(revisions.declarations(tmp_path, ("quality",))) == {
        "android-only",
        "tool",
    }


@pytest.mark.parametrize(
    ("version", "result"),
    [("1.4", "matching"), ("2", "version-mismatch"), ("broken", "invalid-metadata")],
)
def test_published_constraints(monkeypatch, tmp_path, version, result):
    write_manifest(tmp_path, "Example_Pkg>=1,<2")
    installed(monkeypatch, tmp_path, None, version)
    assert revisions.inspect(revisions.declarations(tmp_path)["example-pkg"]).result == result


def test_conflicting_normalized_pins_are_a_configuration_error(tmp_path, capsys):
    write_manifest(tmp_path, REQUIREMENT, f"example-pkg @ git+{URL}@{STALE}")
    assert revisions.main(["check", "--json"], root=tmp_path) == 1
    assert (
        "Conflicting declarations for example-pkg" in json.loads(capsys.readouterr().out)["error"]
    )


@pytest.mark.parametrize(
    "source", [f"git+{URL}@main", f"git+https://token@example.invalid/org/pkg@{PIN}"]
)
def test_reject_unpinned_or_authenticated_sources(tmp_path, capsys, source):
    write_manifest(tmp_path, f"example @ {source}")
    assert revisions.main(["check", "--json"], root=tmp_path) == 1
    assert "token" not in capsys.readouterr().out


def test_editable_repo_uses_local_git_and_protects_dirty_work(monkeypatch, tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(checkout),
            "remote",
            "add",
            "origin",
            "git@example.invalid:org/library.git",
        ],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(checkout),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "Fixture",
        ],
        check=True,
    )
    commit = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    write_manifest(tmp_path, REQUIREMENT.replace(PIN, commit))
    installed(
        monkeypatch,
        tmp_path,
        {"url": checkout.as_uri(), "dir_info": {"editable": True}},
    )
    dep = revisions.declarations(tmp_path)["example-pkg"]
    matching = revisions.inspect(dep)
    assert matching.result == "matching"
    pip = Mock(return_value=subprocess.CompletedProcess([], 0))
    with monkeypatch.context() as patch:
        patch.setattr(revisions.subprocess, "run", pip)
        assert revisions.synchronize(dep, matching, dry_run=False)
        pip.assert_not_called()
    (checkout / "local-work").write_text("keep this")
    status = revisions.inspect(dep)
    assert status.editable and status.result == "dirty-editable"
    assert not revisions.synchronize(dep, status, dry_run=False)
    monkeypatch.setattr(revisions.subprocess, "run", pip)
    assert revisions.synchronize(dep, status, dry_run=True, replace_local=True)
    pip.assert_not_called()
    installed(monkeypatch, tmp_path, git_metadata(commit))
    assert revisions.synchronize(dep, status, dry_run=False, replace_local=True)
    assert "--force-reinstall" in pip.call_args.args[0]
    assert pip.call_args.args[0][-1] == dep.target
    assert (checkout / "local-work").read_text() == "keep this"


def test_local_package_source(monkeypatch, tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    write_manifest(tmp_path, f"example_pkg @ {checkout.as_uri()}")
    installed(monkeypatch, tmp_path, {"url": checkout.as_uri(), "dir_info": {}})
    assert revisions.inspect(revisions.declarations(tmp_path)["example-pkg"]).result == "matching"


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("dry-run", 0), ("failed", 1), ("stale", 1), ("updated", 0), ("matching", 0)],
)
def test_sync_from_selected_interpreter(monkeypatch, tmp_path, mode, expected):
    write_manifest(tmp_path, REQUIREMENT)
    installed(monkeypatch, tmp_path, git_metadata(PIN if mode == "matching" else STALE))
    environment = tmp_path / "selected Python"
    monkeypatch.setattr(sys, "executable", str(environment))

    def install(command, **kwargs):
        if command == [str(environment), "-m", "forge_ci.dependencies"]:
            assert mode in {"updated", "matching"}
            return subprocess.CompletedProcess(command, 0)
        assert command[:4] == [str(environment), "-m", "pip", "install"]
        assert command[-1] == REQUIREMENT
        if "--force-reinstall" in command:
            assert mode == "stale"
            assert "--no-deps" in command
        else:
            assert "--no-deps" not in command
        assert ("--dry-run" in command) == (mode == "dry-run")
        assert kwargs["check"] is False
        if mode == "updated":
            installed(monkeypatch, tmp_path, git_metadata())
        return subprocess.CompletedProcess(command, int(mode == "failed"))

    runner = Mock(side_effect=install)
    monkeypatch.setattr(revisions.subprocess, "run", runner)
    flags = ["--dry-run"] if mode == "dry-run" else []
    assert revisions.main(["sync", "Example.Pkg", *flags], root=tmp_path) == expected
    assert runner.call_count == (2 if mode in {"updated", "matching", "stale"} else 1)


def test_actual_interpreter_selection_uses_its_metadata(tmp_path):
    suites = [tmp_path / name for name in (".venv-quality", "runtime venv")]
    write_manifest(tmp_path, REQUIREMENT)
    interpreter = Path(sys.executable)
    for index, suite in enumerate(suites):
        subprocess.run([interpreter, "-m", "venv", "--without-pip", suite], check=True)
        selected = suite / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        site_path = Path(
            subprocess.check_output(
                [
                    selected,
                    "-c",
                    "import sysconfig; print(sysconfig.get_path('purelib'))",
                ],
                text=True,
            ).strip()
        )
        dist = site_path / "example_pkg-1.0.dist-info"
        dist.mkdir()
        (dist / "METADATA").write_text("Name: Example_Pkg\nVersion: 1.0\n")
        (dist / "direct_url.json").write_text(
            json.dumps(
                git_metadata()
                if index == 0
                else {"url": (tmp_path / "old.whl").as_uri(), "archive_info": {}}
            )
        )
        outcome = subprocess.run(
            [
                interpreter,
                "-m",
                "forge_ci",
                "--repo",
                tmp_path,
                "dependencies",
                "check",
                "--python",
                selected,
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert outcome.returncode == index, outcome.stderr
        assert Path(json.loads(outcome.stdout)["python"]) == selected
        assert json.loads(outcome.stdout)["environment"] == (
            "quality" if index == 0 else "selected"
        )
        if index == 1:
            command = [
                interpreter,
                "-m",
                "forge_ci",
                "--repo",
                tmp_path,
                "dependencies",
                "sync",
                "--python",
                selected,
                "--environment",
                "runtime",
                "--dry-run",
                "example-pkg",
            ]
            blocked = subprocess.run(command, capture_output=True, text=True, check=False)
            assert blocked.returncode == 1
            preview = subprocess.run(
                [*command, "--replace-local"],
                capture_output=True,
                text=True,
                check=True,
            )
            assert f"Python (runtime): {selected}" in preview.stdout
            assert f"would replace the local/editable installation with {PIN}" in preview.stdout
            assert json.loads((dist / "direct_url.json").read_text())["archive_info"] == {}


def test_credentials_are_never_reported(monkeypatch, tmp_path, capsys):
    write_manifest(tmp_path, REQUIREMENT)
    installed(
        monkeypatch,
        tmp_path,
        git_metadata(STALE, "https://private:secret@example.invalid/org/library.git?token=secret"),
    )
    assert revisions.main(["status", "--json"], root=tmp_path) == 0
    message = capsys.readouterr().out
    assert "example.invalid/org/library" in message
    assert "private" not in message and "secret" not in message
    assert not revisions.check(tmp_path)
    error = capsys.readouterr().err
    assert (
        PIN in error and STALE in error and sys.executable in error and "dependencies sync" in error
    )


def test_quality_stage_blocks_pytest_and_ruff(tmp_path):
    from quality_helpers import qualified_command

    write_manifest(tmp_path, REQUIREMENT)
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n[quality]\nstages = ["check", "test"]\n'
    )
    (tmp_path / "test_probe.py").write_text("raise AssertionError('unexpected execution')\n")
    result = subprocess.run(
        qualified_command(tmp_path, "validate"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "FAIL  Dependency revisions" in result.stdout
    assert "NOT EVALUATED  Ruff advisory lint" in result.stdout
    assert "NOT EVALUATED  Ruff mandatory lint" in result.stdout
    assert "NOT EVALUATED  pytest" in result.stdout


def test_hosted_provisioning_checks_with_consumer_interpreter():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/hosted-validation.yml").read_text()
    gate = "consumer quality --check --plain"
    assert workflow.index("consumer consumer-setup &&") < workflow.index(gate)
    assert workflow.count(gate) == 1 and "pip check" not in workflow
    action = (root / ".github/actions/provision-quality/action.yml").read_text()
    assert 'verifier = engine / "forge_ci/revisions.py"' in action
    assert 'sys.executable, "-I", str(verifier), "check", *flags' in action
    assert 'hosted_setup(Path.cwd(), engine / "repositories.toml", sys.argv[2])' in action


def test_project_setup_guard_preserves_local_checkout(monkeypatch, tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_text(
        "[project]\ndependencies = " + json.dumps([REQUIREMENT])
    )
    checkout = tmp_path / "checkout"
    installed(
        monkeypatch,
        tmp_path,
        {"url": checkout.as_uri(), "dir_info": {"editable": True}},
    )
    assert revisions.main(["protect"], root=tmp_path) == 1
    assert "could replace a local or editable dependency" in capsys.readouterr().err


def test_deleted_local_editable_is_unverifiable(monkeypatch, tmp_path):
    checkout = tmp_path / "deleted"
    write_manifest(tmp_path, f"example_pkg @ {checkout.as_uri()}")
    installed(
        monkeypatch,
        tmp_path,
        {"url": checkout.as_uri(), "dir_info": {"editable": True}},
    )
    status = revisions.inspect(revisions.declarations(tmp_path)["example-pkg"])
    assert status.editable and status.result == "unverifiable"


def test_local_sync_does_not_fetch_build_dependencies(monkeypatch, tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    write_manifest(tmp_path, f"example_pkg @ {checkout.as_uri()}")
    dep = revisions.declarations(tmp_path)["example-pkg"]
    verified = revisions.Status(dep.name, dep.source, result="matching")
    monkeypatch.setattr(revisions, "inspect", Mock(return_value=verified))
    pip = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(revisions.subprocess, "run", pip)
    assert revisions.synchronize(dep, revisions.Status(dep.name, dep.source), dry_run=False)
    assert "--no-build-isolation" in pip.call_args.args[0]
    assert "--no-deps" in pip.call_args.args[0]


def test_local_wheel_replacement_is_verified(monkeypatch, tmp_path, capsys):
    write_manifest(tmp_path, REQUIREMENT)
    installed(
        monkeypatch,
        tmp_path,
        {
            "url": (tmp_path / "old.whl").as_uri(),
            "archive_info": {},
        },
    )
    pip = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(revisions.subprocess, "run", pip)
    assert revisions.main(["sync", "example-pkg"], root=tmp_path) == 1
    assert "--replace-local" in capsys.readouterr().err
    pip.assert_not_called()
    assert revisions.main(["sync", "example-pkg", "--replace-local"], root=tmp_path) == 1
    assert "verification after installation failed" in capsys.readouterr().err
    assert pip.call_args.args[0][-1] == REQUIREMENT


def test_replacement_declared_as_source_directory_requires_manual_repair(
    monkeypatch, tmp_path, capsys
):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    write_manifest(tmp_path, f"example_pkg @ {checkout.as_uri()}")
    installed(
        monkeypatch,
        tmp_path,
        {"url": (tmp_path / "old.whl").as_uri(), "archive_info": {}},
    )
    pip = Mock()
    monkeypatch.setattr(revisions.subprocess, "run", pip)
    assert revisions.main(["sync", "--replace-local", "--dry-run"], root=tmp_path) == 1
    assert "build a wheel from a separate copy" in capsys.readouterr().err
    pip.assert_not_called()
