"""Exercise transaction, interpreter and release trust boundaries without full validation."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_ci import environment, maintenance
from forge_ci.maintenance_assets import reconcile
from forge_ci.maintenance_paths import rename
from forge_ci.publish import git, status
from forge_core.executions import qualification_stages
from forge_release import evidence


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in (
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "CI",
        "GITHUB_ACTIONS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FORGE_CLIPBOARD_MODE", "off")
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    git(root, "init", "-q")
    for name, text in {
        "forge-ci.toml": 'schema_version=1\nlanguage="mixed"\n',
        "forge-maintenance.toml": 'apply=true\ndocuments=["README.md"]\n[rename]\n"Old.py"="old.py"\n"Src"="src"\n',
        "README.md": "[source](Src/file.cpp)   \n\n",
        "Src/file.cpp": '#include "Src/file.h"\n',
        "Old.py": "x = 1\n",
        "main.py": "import Old\nprint(Old.x)\n",
        "CMakeLists.txt": "add_library(app Src/file.cpp)\n",
        "pyproject.toml": '[project.scripts]\napp="Old:run"\n',
        ".github/workflows/run.yml": "run: python Old.py\n",
        "run.sh": "cat Src/file.cpp\n",
    }.items():
        (root / name).parent.mkdir(exist_ok=True, parents=True)
        (root / name).write_text(text)
    git(root, "add", "-A")
    git(
        root,
        "-c",
        "user.email=test@example.org",
        "-c",
        "user.name=test",
        "commit",
        "-qm",
        "fixture",
    )
    return root


def test_transaction(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(maintenance, "correct", lambda root: 0)
    run = Mock(return_value=1)
    monkeypatch.setattr(maintenance, "revalidate", run)
    assert maintenance.maintain(repo, dry=True, push=False, plain=True) == 0
    assert not status(repo)
    run.assert_not_called()
    assert "PARTIAL" in capsys.readouterr().out
    with pytest.raises(ValueError, match="Qualification failed"):
        maintenance.maintain(repo, dry=False, push=False, plain=True)
    assert not status(repo)
    assert "ROLLED BACK" in capsys.readouterr().out
    run.return_value = 0
    assert maintenance.maintain(repo, dry=False, push=False, plain=True) == 0
    assert "RESOLVED" in capsys.readouterr().out
    assert (repo / "main.py").read_text().startswith("import old as Old")
    assert (repo / "src/file.cpp").is_file()
    assert "old:run" in (repo / "pyproject.toml").read_text()
    assert "old.py" in (repo / ".github/workflows/run.yml").read_text()
    for name in ("CMakeLists.txt", "run.sh", "README.md"):
        assert "src/file.cpp" in (repo / name).read_text()
    assert not git(repo, "diff", "--cached")
    git(repo, "add", "-A")
    git(
        repo,
        "-c",
        "user.email=test@example.org",
        "-c",
        "user.name=test",
        "commit",
        "-qm",
        "corrected",
    )
    assert maintenance.maintain(repo, dry=False, push=False, plain=True) == 0
    assert not status(repo)


def test_rollback_preserves_external_edits(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never reverse a patch over changes made during qualification."""
    monkeypatch.setattr(maintenance, "correct", lambda root: 0)

    def fail(root: Path, env: dict[str, str], report: object) -> int:
        assert "GIT_INDEX_FILE" not in env
        (root / "main.py").write_text("external edit\n")
        return 1

    monkeypatch.setattr(maintenance, "revalidate", fail)
    with pytest.raises(ValueError, match="Qualification failed"):
        maintenance.maintain(repo, dry=False, push=False, plain=True)
    assert (repo / "main.py").read_text() == "external edit\n"
    assert not git(repo, "diff", "--cached")


def test_preserve(repo: Path) -> None:
    with pytest.raises(ValueError, match="collision"):
        rename(repo, {"Old.py": "MAIN.py"})
    with pytest.raises(ValueError, match="authority"):
        maintenance.maintain(repo, dry=False, push=True, plain=True)
    (repo / "Old.py").write_text("user changes")
    with pytest.raises(ValueError, match="clean"):
        maintenance.maintain(repo, dry=False, push=False, plain=True)
    assert (repo / "Old.py").read_text() == "user changes"


def test_maintenance_dirty_diagnostics(repo: Path) -> None:
    """Explain dirty checkout failures without attributing or discarding edits."""
    (repo / "Old.py").write_text("user changes")
    git(repo, "add", "Old.py")
    (repo / "main.py").write_text("unstaged changes")
    (repo / "untracked.txt").write_text("untracked")
    with pytest.raises(ValueError, match="clean checkout") as failure:
        maintenance.policy(repo)
    message = str(failure.value)
    assert "Tracked forge-maintenance.toml: PASS" in message
    assert "Working tree clean: FAIL" in message
    assert "M  Old.py" in message
    assert " M main.py" in message
    assert "?? untracked.txt" in message
    assert "Changes unverified" in message
    assert "Previous qualification" not in message
    assert (repo / "Old.py").read_text() == "user changes"


def test_maintenance_untracked_policy_diagnostics(repo: Path) -> None:
    """Report missing policy tracking independently of checkout cleanliness."""
    git(repo, "rm", "--cached", "forge-maintenance.toml")
    with pytest.raises(ValueError, match="Maintenance prerequisites failed") as failure:
        maintenance.policy(repo)
    message = str(failure.value)
    assert "Tracked forge-maintenance.toml: FAIL" in message
    assert "Working tree clean: FAIL" in message
    assert "Review and track forge-maintenance.toml" in message


@pytest.mark.parametrize("language", ["c", "cpp", "python", "mixed"])
@pytest.mark.parametrize("termux", [False, True])
def test_language_gate(
    repo: Path, language: str, termux: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    if termux:
        monkeypatch.setenv("TERMUX_VERSION", "test")
    (repo / "forge-ci.toml").write_text(f'schema_version=1\nlanguage="{language}"')
    monkeypatch.setattr(environment, "selected_python", lambda root: Path(sys.executable))
    verify = Mock()
    monkeypatch.setattr(environment, "verify_interpreter", verify)
    monkeypatch.setattr(environment, "require_baseline", Mock())
    environment.qualify_environment(repo, "setup-tools", [], hosted=False)
    assert not verify.call_args.kwargs.get("tests")
    environment.qualify_environment(repo, "validate", [], hosted=False)
    assert bool(verify.call_args.kwargs.get("tests")) == (language in {"python", "mixed"})


def test_transfer(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    current = {"fingerprint": "abc"}
    monkeypatch.setattr(evidence, "environment_receipt", lambda *args: current.copy())
    name = "example/project"

    def run() -> int:
        stages = qualification_stages.get()
        assert stages is not None
        stages["python"] = [
            ("pytest", "PASS", 1, 0),
            ("Tool preflight", "PASS", 1, 0),
            ("Environment preflight", "PASS", 1, 0),
            ("mypy", "PASS", 1, 0),
            ("Dependency revisions", "PASS", 1, 0),
        ]
        stages["native"] = [
            ("Native formatting", "PASS", 1, 0),
            ("Native matrix", "PASS", 1, 0),
            ("Native tests", "PASS", 1, 0),
        ]
        return 0

    assert evidence.qualify(repo, name, run) == 0
    rerun = Mock(side_effect=run)
    assert evidence.qualify(repo, name, rerun) == 0
    rerun.assert_called_once()  # Incomplete native provenance must still force a fresh run.
    key = tmp_path / "key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    path = tmp_path / "receipt"
    evidence.transfer(repo, name, path, key, receive=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "other"))
    evidence.transfer(repo, name, path, key, receive=True)
    evidence.require_local(name, evidence.checkout(repo), root=repo)
    path.write_text(path.read_text().replace("pytest", "missing"))
    with pytest.raises(ValueError, match="Untrusted"):
        evidence.transfer(repo, name, path, key, receive=True)
    sha = evidence.checkout(repo)
    current["fingerprint"] = "different"
    with pytest.raises(ValueError, match="environment"):
        evidence.require_local(name, sha, root=repo)
    assert evidence.qualify(repo, name, lambda: 1, force=True) == 1
    with pytest.raises(ValueError):
        evidence.require_local(name, sha, root=repo)


def test_native_clean_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise real isolated imports with pytest deliberately unavailable."""
    real = subprocess.run

    def without_pytest(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "forge_ci.cli" in command[-1]:
            command[-1] = "import sys;sys.modules['pytest']=None;" + command[-1]
        return real(command, text=True, capture_output=True, check=False, timeout=30)

    monkeypatch.setattr(subprocess, "run", without_pytest)
    environment.verify_interpreter(Path(sys.executable), hosted=True)
    with pytest.raises(ValueError, match="ModuleNotFoundError"):
        environment.verify_interpreter(Path(sys.executable), hosted=True, tests=True)


def test_ruff_preview(repo: Path) -> None:
    """Run only the existing correction adapter on a disposable Python project."""
    (repo / "forge-ci.toml").write_text('schema_version=1\nlanguage="python"\n')
    (repo / "main.py").write_text("import os\nx=1\n")
    git(repo, "add", "-A")
    git(
        repo, "-c", "user.email=test@example.org", "-c", "user.name=test", "commit", "-qm", "python"
    )
    assert maintenance.maintain(repo, dry=True, push=False, plain=True) == 0
    assert not status(repo)


def test_upgrade_and_repair(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refresh once after drift, without pip-installing platform tools directly."""
    monkeypatch.setattr(
        maintenance, "policy", lambda root: {"tools": True, "apply": True, "doxygen": []}
    )
    monkeypatch.setattr(environment, "verify_interpreter", Mock())
    monkeypatch.setattr(environment, "require_baseline", Mock(side_effect=ValueError("drift")))
    monkeypatch.setenv("TERMUX_VERSION", "test")
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    maintenance.tools(repo, repo / "venv/bin/python")
    calls = [call.args[0] for call in run.call_args_list]
    assert sum("setup-tools" in command for command in calls) == 1
    assert any("forge_ci.verify_tools" in command for command in calls)
    assert all("pip" not in command for command in calls)


def test_style_and_ambiguity(repo: Path) -> None:
    """Reject ambiguous modules before any moves."""
    from forge_ci.maintenance_paths import conventions

    assert conventions({Path("lib/HTTPClient.py")}, {"lib/*.py": "snake_case"}) == {
        "lib/HTTPClient.py": "lib/http_client.py"
    }
    (repo / "Src/Old.py").touch()
    git(repo, "add", "Src/Old.py")
    with pytest.raises(ValueError, match="Ambiguous"):
        rename(repo, {"Old.py": "old.py"})
    assert (repo / "Old.py").exists()


def test_nonconverging(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Discard oscillating corrections without touching source."""

    def toggle(candidate: Path) -> int:
        path = candidate / "main.py"
        path.write_text(path.read_text() + "\n")
        return 0

    monkeypatch.setattr(maintenance, "correct", toggle)
    with pytest.raises(ValueError, match="limit"):
        maintenance.maintain(repo, dry=False, push=False, plain=True)
    assert not status(repo)


def test_managed_assets(repo: Path) -> None:
    """An approved old revision can be replaced once. Preserve unknown changes."""
    config = maintenance.policy(repo)
    path = repo / ".github/workflows/run.yml"
    config["managed"] = {
        ".github/workflows/run.yml": {
            "source": "run.sh",
            "previous": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    }
    config["executable"] = {"run.sh": True}
    reconcile(repo, config)
    reconcile(repo, config)
    assert path.read_bytes() == (repo / "run.sh").read_bytes()
    assert (repo / "run.sh").stat().st_mode & 0o111
    path.write_text("custom")
    with pytest.raises(ValueError, match="Unrecognized"):
        reconcile(repo, config)
    assert path.read_text() == "custom"


def test_incomplete_and_expired(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail closed even when a runner returns zero with missing adapter results."""
    monkeypatch.setattr(evidence, "environment_receipt", lambda *args: {"fingerprint": "test"})
    with pytest.raises(ValueError, match="adapter"):
        evidence.qualify(repo, "example/project", lambda: 0)
    with pytest.raises(ValueError, match="expired"):
        evidence.verify({"state": "verified", "issued": 0}, {})
    stages = {"native": [["Native formatting", "PASS", 0], ["Native matrix", "SKIP", 0]]}
    with pytest.raises(ValueError, match="unsuccessful"):
        evidence.check_stages(
            {"language": "c", "stages": stages, "stage_digest": evidence.fingerprint(stages)}
        )


def test_tool_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    from forge_ci.verify_tools import check_tool

    failure = subprocess.CalledProcessError(1, ["pytest"], stderr="ImportError: missing plugin")
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=failure))
    assert "ImportError: missing plugin" in (check_tool("pytest") or "")


@pytest.mark.parametrize(
    ("arguments", "hosted", "automatic"),
    [
        (["validate"], False, True),
        (["fix"], False, True),
        (["fix", "--autonomous"], False, True),
        (["validate", "--dry-run"], False, True),
        (["fix", "--dry-run"], False, True),
        (["validate", "--no-fix"], False, False),
        (["fix", "--no-fix"], False, False),
        (["quality", "--check"], False, False),
        (["validate", "--profile", "release"], False, False),
        (["validate", "--profile", "full", "--evidence-repository", "org/repo"], False, False),
        (["validate"], True, False),
        (["fix"], True, False),
    ],
)
def test_policy_routing(repo: Path, arguments: list[str], hosted: bool, automatic: bool) -> None:
    """Only eligible local calls may enter the correction transaction."""
    from forge_ci.cli_arguments import quality_parser, validation_profile

    parser = quality_parser()
    args = parser.parse_args(["--repo", str(repo), *arguments])
    validation_profile(parser, args, arguments, hosted, False)
    assert maintenance.correction_mode(args, hosted=hosted, forwarded=False) is automatic
    if not automatic:
        assert args.action == "validate"


def test_revalidation_is_read_only(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mandatory gate failures must propagate without reentering correction."""
    follow = Mock(return_value=subprocess.CompletedProcess([], 1))
    monkeypatch.setattr("forge_ci.native_diagnostics.run_followed", follow)
    assert maintenance.revalidate(repo, {}, Mock(live=None)) == 1
    command = follow.call_args.args[3]
    assert "validate" in command and "--no-fix" in command and "full" in command


def test_policy_denies_push(repo: Path) -> None:
    """Correction authority alone cannot grant publication."""
    from forge_ci.cli_arguments import quality_parser

    args = quality_parser().parse_args(["--repo", str(repo), "fix", "--push"])
    with pytest.raises(ValueError, match="Publication authority"):
        maintenance.correction_mode(args, hosted=False, forwarded=False)


@pytest.mark.parametrize(
    ("preference", "dry", "expected"),
    [(None, False, True), (False, False, False), (None, True, False)],
)
def test_policy_publication(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    preference: bool | None,
    dry: bool,
    expected: bool,
) -> None:
    """Publish qualified corrections by policy unless explicitly disabled."""
    path = repo / "forge-maintenance.toml"
    path.write_text("publish=true\n" + path.read_text())
    git(repo, "add", "forge-maintenance.toml")
    git(
        repo, "-c", "user.email=test@example.org", "-c", "user.name=test", "commit", "-qm", "policy"
    )
    monkeypatch.setattr(maintenance, "correct", lambda root: 0)
    monkeypatch.setattr(maintenance, "revalidate", Mock(return_value=0))
    publication = Mock()
    publication.return_value.finish.return_value = 0
    monkeypatch.setattr(maintenance, "Publication", publication)
    assert maintenance.maintain(repo, dry=dry, push=preference, plain=True) == 0
    assert publication.called is expected
    assert publication.return_value.finish.called is expected


def test_escape_transaction(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise scope, failed qualification, cancellation and convergence together."""
    (repo / "forge-maintenance.toml").write_text("apply=true\n")
    (repo / "forge-ci.toml").write_text(
        'schema_version=1\nlanguage="python"\n[scope]\nexclude=["ignored.py"]\n'
    )
    source = b"x = 1\\n\n"
    for name in ("owned.py", "ignored.py"):
        (repo / name).write_bytes(source)
    git(repo, "add", "-A")
    commit = ("-c", "user.email=test@example.org", "-c", "user.name=test", "commit", "-qm")
    git(repo, *commit, "escape fixture")
    monkeypatch.setattr(maintenance, "correct", lambda root: 0)
    qualify = Mock(side_effect=[1, 130, 0, 0])
    monkeypatch.setattr(maintenance, "revalidate", qualify)
    for code in (1, 130):
        with pytest.raises(maintenance.QualificationFailure) as failure:
            maintenance.maintain(repo, dry=False, push=False, plain=True)
        assert failure.value.status == code
        assert not status(repo)
        assert (repo / "owned.py").read_bytes() == source
    assert maintenance.maintain(repo, dry=False, push=False, plain=True) == 0
    assert (repo / "owned.py").read_bytes() == b"x = 1\n"
    assert (repo / "ignored.py").read_bytes() == source
    git(repo, "add", "-A")
    git(repo, *commit, "qualified")
    assert maintenance.maintain(repo, dry=False, push=False, plain=True) == 0
    assert not status(repo)
    assert qualify.call_count == 4


def test_interactive_repair_uses_owner(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stream automatic provisioning without starting a second Rich session."""
    from forge_core.live_report import LiveReport, active_report

    monkeypatch.setattr(
        maintenance, "policy", lambda root: {"tools": True, "apply": True, "doxygen": []}
    )
    monkeypatch.setattr(environment, "verify_interpreter", Mock())
    monkeypatch.setattr(environment, "require_baseline", Mock(side_effect=ValueError("drift")))
    monkeypatch.setattr(subprocess, "run", Mock())
    follow = Mock(return_value=subprocess.CompletedProcess([], 130))
    monkeypatch.setattr("forge_ci.native_diagnostics.run_followed", follow)
    owner = LiveReport(plain=True)
    owner.live = Mock()
    token = active_report.set(owner)
    try:
        with pytest.raises(subprocess.CalledProcessError) as failure:
            maintenance.tools(repo, repo / "venv/bin/python")
        assert failure.value.returncode == 130
        assert follow.call_args.args[1] is owner
        assert follow.call_args.args[3][-1] == "setup-tools"
        assert follow.call_args.kwargs["env"]["FORGE_STAGE_STREAM"] == "1"
        owner.live.stop.assert_not_called()
    finally:
        active_report.reset(token)
        owner.close()


def commit_maintenance_fixture(repo: Path) -> None:
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=test@example.org", "-c", "user.name=test", "commit", "-qm", "scope")


@pytest.mark.parametrize("initialized", [True, False])
def test_opaque_maintenance_entries(
    repo: Path, monkeypatch: pytest.MonkeyPatch, initialized: bool
) -> None:
    """Exercise real Gitlinks without a network, including failed qualification."""
    upstream = repo.parent / "upstream"
    upstream.mkdir()
    git(upstream, "init", "-q")
    (upstream / "Old.py").write_text("untouched\n")
    commit_maintenance_fixture(upstream)
    module = "sources/vendor"
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(upstream), module)
    deploy = repo / "deploy"
    deploy.mkdir()
    script = deploy / "install.sh"
    script.write_text("cat Src/file.cpp\n")
    outside = repo.parent / "external"
    outside.write_text("Old.py  \n")
    link = repo / "linked.md"
    link.symlink_to(outside)
    (repo / "dangling").symlink_to("absent")
    (repo / "forge-ci.toml").write_text('[scope]\nexclude=["deploy","sources"]\n')
    commit_maintenance_fixture(repo)
    if not initialized:
        git(repo, "submodule", "deinit", "-f", "--", module)
    index = git(repo, "ls-files", "--stage", "-z")
    assert b"160000 " + git(upstream, "rev-parse", "HEAD").strip() in index

    def correct(candidate: Path) -> int:
        assert not os.path.lexists(candidate / "linked.md")
        assert not (candidate / module / "Old.py").exists()
        assert (candidate / "deploy/install.sh").read_text() == "cat Src/file.cpp\n"
        return 0

    monkeypatch.setattr(maintenance, "correct", correct)
    qualify = Mock(side_effect=[1, 0])
    monkeypatch.setattr(maintenance, "revalidate", qualify)
    assert maintenance.maintain(repo, dry=True, push=False, plain=True) == 0
    qualify.assert_not_called()
    assert not status(repo)
    with pytest.raises(maintenance.QualificationFailure):
        maintenance.maintain(repo, dry=False, push=False, plain=True)
    assert not status(repo)
    assert (repo / "Old.py").read_text() == "x = 1\n"
    assert maintenance.maintain(repo, dry=False, push=False, plain=True) == 0
    assert (repo / "old.py").read_text() == "x = 1\n"
    assert script.read_text() == "cat Src/file.cpp\n"
    assert git(repo, "ls-files", "--stage", "-z") == index
    assert link.readlink() == outside and outside.read_text() == "Old.py  \n"
    assert (repo / "dangling").readlink() == Path("absent")
    if initialized:
        assert (repo / module / "Old.py").read_text() == "untouched\n"
        assert not status(repo / module)
    else:
        assert not list((repo / module).iterdir())


@pytest.mark.parametrize("dry", [True, False])
def test_delegated_fixer_cannot_change_deployment(
    repo: Path, monkeypatch: pytest.MonkeyPatch, dry: bool
) -> None:
    (repo / "forge-ci.toml").write_text('[scope]\nexclude=["deploy"]\n')
    (repo / "deploy").mkdir()
    target = repo / "deploy/service"
    target.write_text("original")
    commit_maintenance_fixture(repo)

    def unsafe(candidate: Path) -> int:
        (candidate / "deploy/service").write_text("unexpected")
        return 0

    monkeypatch.setattr(maintenance, "correct", unsafe)
    with pytest.raises(ValueError, match=r"deploy/service .*regular file"):
        maintenance.maintain(repo, dry=dry, push=False, plain=True)
    assert target.read_text() == "original"
    assert not status(repo)


def test_explicit_maintenance_targets(repo: Path) -> None:
    from forge_ci.maintenance_paths import regular

    (repo / "deploy").mkdir()
    (repo / "deploy/script").write_text("original")
    (repo / "external").symlink_to(repo.parent)
    (repo / "forge-ci.toml").write_text('[scope]\nexclude=["deploy"]\n')
    commit_maintenance_fixture(repo)
    with pytest.raises(ValueError, match=r"deploy .*directory"):
        regular(repo, "deploy")
    with pytest.raises(ValueError, match=r"external/anything .*symbolic link"):
        regular(repo, "external/anything")
    with pytest.raises(ValueError, match=r"deploy/script .*regular file"):
        rename(repo, {"deploy": "other"})
    config = maintenance.policy(repo)
    config["documents"] = ["external"]
    with pytest.raises(ValueError, match=r"external .*symbolic link"):
        reconcile(repo, config)
    assert not status(repo)


def test_maintenance_error_without_usage(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from forge_ci import cli

    monkeypatch.setattr(
        sys, "argv", ["forge-ci", "--repo", str(repo), "fix", "--dry-run", "--plain"]
    )
    monkeypatch.setattr(cli, "qualify_environment", Mock(return_value=None))
    failure = ValueError("Protected path changed: vendor/lib (Git submodule)")
    monkeypatch.setattr(maintenance, "maintain", Mock(side_effect=failure))
    assert cli.main() == 2
    captured = capsys.readouterr()
    assert str(failure) in captured.err
    assert "usage:" not in (captured.out + captured.err).lower()


def test_gitlink_identity_cannot_be_replaced(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Protect even a Gitlink outside configured exclusions."""
    original = git(repo, "rev-parse", "HEAD").strip().decode()
    (repo / "vendor").mkdir()
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{original},vendor")
    git(repo, "-c", "user.email=test@example.org", "-c", "user.name=test", "commit", "-qm", "link")

    def replace_pointer(candidate: Path) -> int:
        other = git(candidate, "rev-parse", "HEAD").strip().decode()
        git(candidate, "update-index", "--cacheinfo", f"160000,{other},vendor")
        return 0

    monkeypatch.setattr(maintenance, "correct", replace_pointer)
    with pytest.raises(ValueError, match=r"vendor .*Git submodule"):
        maintenance.maintain(repo, dry=False, push=False, plain=True)
    assert git(repo, "rev-parse", ":vendor").strip().decode() == original
    assert not status(repo)


@pytest.mark.parametrize("action", ["fix", "quality"])
def test_local_retention(
    repo: Path, monkeypatch: pytest.MonkeyPatch, action: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep local corrections and existing user edits even when qualification fails."""
    (repo / "main.py").write_text("import Old\nprint(Old.x)\n# work in progress\n")
    git(repo, "add", "main.py")
    index = git(repo, "write-tree")
    (repo / "README.md").write_text("[source](Src/file.cpp)   \n\nUser note\n")
    monkeypatch.setattr(maintenance, "correct", lambda root: 0)
    qualify = Mock(return_value=7)
    monkeypatch.setattr(maintenance, "revalidate", qualify)
    if action == "fix":
        assert (
            maintenance.maintain(repo, dry=False, push=False, plain=True, local_action=action) == 0
        )
        qualify.assert_not_called()
    else:
        with pytest.raises(maintenance.QualificationFailure) as failure:
            maintenance.maintain(repo, dry=False, push=False, plain=True, local_action=action)
        assert failure.value.status == 7
        qualify.assert_called_once()
    output = capsys.readouterr().out
    assert "Corrections: retained" in output
    assert ("Qualification: skipped" if action == "fix" else "Qualification: failed") in output
    assert "Rollback complete" not in output
    assert git(repo, "write-tree") == index
    assert (repo / "main.py").read_text().startswith("import old as Old")
    assert "# work in progress" in (repo / "main.py").read_text()
    assert "User note" in (repo / "README.md").read_text()

    from forge_ci.maintenance_recovery import _scope

    receipt = evidence.latest("maintenance-retained", _scope(repo), authenticated_only=True)
    assert receipt["mixed"] is True
    assert receipt["result"] == (None if action == "fix" else 7)
    assert receipt["revision"] == git(repo, "rev-parse", "HEAD").strip().decode()
    assert receipt["correction"] != receipt["snapshot"]["diff"]
    with pytest.raises(ValueError, match="clean checkout") as blocked:
        maintenance.policy(repo)
    assert "plus pre-existing changes" in str(blocked.value)
    expected = "skipped (fix only)" if action == "fix" else "failed (7)"
    assert f"Previous qualification: {expected}" in str(blocked.value)


@pytest.mark.parametrize("result", [0, 7])
def test_retained_recovery(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], result: int
) -> None:
    """Recover the exact stage log through maintenance while keeping the clean gate."""
    from forge_core.live_report import LiveReport

    log = repo.parent / "stage.log"
    log.write_text("stage diagnostics")

    def qualify(root: Path, env: dict[str, str], report: LiveReport) -> int:
        report.diagnostic_log = str(log)
        return result

    monkeypatch.setattr(maintenance, "correct", lambda root: 0)
    monkeypatch.setattr(maintenance, "revalidate", qualify)
    if result:
        with pytest.raises(maintenance.QualificationFailure):
            maintenance.maintain(repo, dry=False, push=False, plain=True, local_action="quality")
    else:
        maintenance.maintain(repo, dry=False, push=False, plain=True, local_action="quality")
    capsys.readouterr()
    before = status(repo)
    with pytest.raises(ValueError, match="clean checkout"):
        maintenance.maintain(repo, dry=False, push=False, plain=True)
    output = capsys.readouterr().out
    assert "Changes match retained Forge CI corrections" in output
    outcome = "failed (7)" if result else "passed"
    assert f"Previous qualification: {outcome}" in output
    assert f"Diagnostic log: {log}" in output
    assert status(repo) == before
    log.unlink()
    with pytest.raises(ValueError, match="Diagnostic log: unavailable"):
        maintenance.policy(repo)


@pytest.mark.parametrize(
    "change", ["content", "stage", "new", "branch", "revision", "move", "remote", "seal", "age"]
)
def test_unverified_retention(repo: Path, monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    """Never infer provenance from status alone or from untrusted history."""
    from contextlib import closing

    monkeypatch.setattr(maintenance, "correct", lambda root: 0)
    maintenance.maintain(repo, dry=False, push=False, plain=True, local_action="fix")
    if change == "content":
        (repo / "main.py").write_text("different unstaged content")
    elif change == "stage":
        git(repo, "add", "main.py")
    elif change == "new":
        (repo / "extra").write_text("unrelated")
    elif change == "branch":
        git(repo, "switch", "-c", "another")
    elif change == "revision":
        git(
            repo,
            "-c",
            "user.email=test@example.org",
            "-c",
            "user.name=test",
            "commit",
            "--allow-empty",
            "-qm",
            "advance",
        )
    elif change == "move":
        repo = repo.rename(repo.parent / "moved")
    elif change == "remote":
        git(repo, "remote", "add", "origin", "example.invalid/other")
    elif change == "seal":
        with closing(evidence.database()) as db, db:
            db.execute("UPDATE receipt_heads SET seal='invalid' WHERE kind='maintenance-retained'")
    else:
        import time

        now = time.time()
        monkeypatch.setattr(time, "time", lambda: now + 31 * 86400)
    with pytest.raises(ValueError, match="Changes unverified") as blocked:
        maintenance.policy(repo)
    assert "Previous qualification" not in str(blocked.value)


def test_reject_unowned_candidate(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even a misbehaving correction tool cannot edit an independent subsystem."""
    path = repo / "private" / "data.py"
    path.parent.mkdir()
    path.write_text("original\n")
    policy = repo / "forge-ci.toml"
    policy.write_text(policy.read_text() + '[scope]\nsubsystems = ["private"]\n')
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=test@example.org", "-c", "user.name=test", "commit", "-qm", "scope")

    def change(candidate: Path) -> int:
        (candidate / "private/data.py").write_text("changed\n")
        return 0

    monkeypatch.setattr(maintenance, "correct", change)
    with pytest.raises(
        ValueError, match=r"Protected path changed: private/data\.py \(regular file\)"
    ):
        maintenance.maintain(repo, dry=False, push=False, plain=True, local_action="fix")
    assert path.read_text() == "original\n"
    assert not status(repo)


@pytest.mark.parametrize(
    ("arguments", "local_action"),
    [
        (["fix"], "fix"),
        (["quality"], "quality"),
        (["quality", "--check"], "read-only"),
        (["validate", "--test-label", "unit"], "read-only"),
        (["validate", "--changed-tests"], "read-only"),
        (["fix", "--transactional", "--no-push"], None),
        (["quality", "--autonomous", "--no-push"], None),
    ],
)
def test_local_cli_modes(
    repo: Path, monkeypatch: pytest.MonkeyPatch, arguments: list[str], local_action: str | None
) -> None:
    """Route local operations before invoking any managed tool or correction."""
    from forge_ci import cli

    monkeypatch.setattr(sys, "argv", ["forge-ci", "--repo", str(repo), *arguments])
    transaction = Mock(return_value=0)
    monkeypatch.setattr(maintenance, "maintain", transaction)
    monkeypatch.setattr(maintenance, "tools", Mock())
    monkeypatch.setattr(environment, "selected_python", lambda root: Path(sys.executable))
    delegate = Mock(return_value=0 if local_action == "read-only" else None)
    monkeypatch.setattr(cli, "qualify_environment", delegate)
    assert cli.main() == 0
    if local_action == "read-only":
        assert delegate.call_args.args[1] == "validate"
        transaction.assert_not_called()
    else:
        transaction.assert_called_once()
        assert transaction.call_args.kwargs["local_action"] == local_action
        assert transaction.call_args.kwargs["push"] is False


@pytest.mark.parametrize("language", ["c", "cpp", "mixed"])
def test_native_validate_transaction(
    repo: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    """Exercise candidate-only formatting, full revalidation and rollback through the CLI."""
    from forge_ci import cli, native_adapter
    from forge_ci.cli_arguments import quality_parser

    (repo / "forge-maintenance.toml").unlink()
    (repo / ".clang-format").write_text("BasedOnStyle: LLVM\n")
    (repo / "forge-ci.toml").write_text(
        f'schema_version=1\nlanguage="{language}"\n[native]\nsource_roots=["Src"]\n'
    )
    source = Path("Src/file.c" if language == "c" else "Src/file.cpp")
    (repo / source).write_text("int  x;\n")
    commit_maintenance_fixture(repo)
    monkeypatch.setattr(cli, "qualify_environment", lambda *args, **kwargs: None)
    monkeypatch.setattr(sys, "argv", ["forge-ci", "--repo", str(repo), "validate", "--plain"])
    publication = Mock()
    monkeypatch.setattr(maintenance, "Publication", publication)

    def format_candidate(root: Path, roots: list[str], *, fix: bool) -> int:
        assert root != repo and roots == ["Src"] and fix
        (root / source).write_text("int x;\n")
        return 0

    monkeypatch.setattr(native_adapter, "format_sources", format_candidate)
    for result in (1, 0):
        qualification = Mock(return_value=result)
        monkeypatch.setattr(maintenance, "revalidate", qualification)
        assert cli.main() == result
        assert qualification.call_args.args[1]["FORGE_MAINTENANCE_PROFILE"] == "full"
        assert (repo / source).read_text() == ("int  x;\n" if result else "int x;\n")
    publication.assert_not_called()
    args = quality_parser().parse_args(["--repo", str(repo), "validate"])
    assert not maintenance.correction_mode(args, hosted=False, forwarded=False)
    commit_maintenance_fixture(repo)
    for option in ("--no-fix", "--static-only", "--skip-tests"):
        args = quality_parser().parse_args(["--repo", str(repo), "validate", option])
        assert not maintenance.correction_mode(args, hosted=False, forwarded=False)
    (repo / "forge-maintenance.toml").write_text("apply=false\n")
    commit_maintenance_fixture(repo)
    args = quality_parser().parse_args(["--repo", str(repo), "validate"])
    assert not maintenance.correction_mode(args, hosted=False, forwarded=False)


@pytest.mark.parametrize("language", ["python", "mixed"])
def test_equivalent_qualification(
    repo: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    """Keep the original sealed result and expiry across an empty commit."""
    name = "example/project"
    tools = [
        "clang-format",
        "clang-tidy",
        "cmake",
        "ctest",
        "cc",
        "gcc",
        "clang",
        "c++",
        "g++",
        "clang++",
    ]
    versions = dict.fromkeys(tools, "1.0")
    overrides = (
        "CC CXX CMAKE_PREFIX_PATH CMAKE_TOOLCHAIN_FILE SDKROOT PKG_CONFIG_PATH CPATH LIBRARY_PATH"
    )
    for key in overrides.split():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        evidence, "environment_receipt", lambda *args: {"fingerprint": "abc", "tools": versions}
    )
    git(repo, "config", "user.name", "test")
    git(repo, "config", "user.email", "test@example.org")
    if language == "python":
        (repo / "forge-ci.toml").write_text('schema_version=1\nlanguage="python"\n')
        git(repo, "commit", "-am", "Python policy")

    def run() -> int:
        stages = qualification_stages.get()
        assert stages is not None
        stages["python"] = [
            (stage, "PASS", 1, 0)
            for stage in (
                "pytest",
                "Tool preflight",
                "Environment preflight",
                "mypy",
                "Dependency revisions",
            )
        ]
        if language == "mixed":
            stages["native"] = [
                ("Native formatting", "WARN", 1, 3),
                ("Native matrix", "PASS", 1, 0),
                ("Native tests", "PASS", 1, 0),
            ]
        return 0

    assert evidence.qualify(repo, name, run) == 0
    rerun = Mock(side_effect=run)
    assert evidence.qualify(repo, name, rerun) == 0
    rerun.assert_not_called()
    assert evidence.qualify(repo, name, rerun, force=True) == 0
    rerun.assert_called_once_with()
    source = evidence.checkout(repo)
    scope = f"{name}@{source}"
    original = evidence.latest("validation", scope)
    git(repo, "commit", "--allow-empty", "-m", "same tree")
    assert evidence.qualify(repo, name, lambda: 1) == 0
    sha = evidence.checkout(repo)
    derived = evidence.require_local(name, sha, root=repo)
    assert derived["derived_from"] == source
    assert derived["issued"] == original["issued"]
    assert evidence.latest("validation", scope) == original
    with monkeypatch.context() as patch:
        patch.setattr(evidence.time, "time", lambda: original["issued"] + 86401)
        with pytest.raises(ValueError, match="expired"):
            evidence.require_local(name, sha, root=repo)
    if language == "mixed":
        with monkeypatch.context() as patch:
            patch.setenv("CMAKE_PREFIX_PATH", "/different-sdk")
            with pytest.raises(ValueError, match="environment"):
                evidence.require_local(name, sha, root=repo)
    with monkeypatch.context() as patch:
        policy = dict(original["severity"], version=99)
        patch.setattr(evidence, "release_severity", lambda _: policy)
        with pytest.raises(ValueError, match="severity"):
            evidence.require_local(name, sha, root=repo)
    evidence.record("validation", scope, dict(original, issued=0))
    with pytest.raises(ValueError, match="untrusted"):
        evidence.require_local(name, sha, root=repo)


def test_legacy_receipt_exact_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing tree metadata can never authorize a different revision."""
    monkeypatch.setattr(evidence, "check_stages", Mock())
    legacy = {"revision": "a" * 40, "issued": evidence.time.time(), "state": "verified"}
    expected = {"revision": "a" * 40, "tree": "b" * 40}
    evidence.verify(legacy, expected)
    with pytest.raises(ValueError, match="revision"):
        evidence.verify(legacy, dict(expected, revision="c" * 40))
    with pytest.raises(ValueError, match="tree"):
        evidence.verify(dict(legacy, derived_from="d" * 40), expected)


@pytest.mark.parametrize("flag", ["", "--no-cache-results", "--force", "--clean", "--live-tests"])
def test_release_cache_dispatch(repo: Path, monkeypatch: pytest.MonkeyPatch, flag: str) -> None:
    """Only normal, complete local release validation may request receipt reuse."""
    from forge_ci import cli

    git(repo, "remote", "add", "origin", "https://github.com/example/project.git")
    monkeypatch.delenv("FORGE_STAGE_STREAM", raising=False)
    monkeypatch.setattr(cli, "qualify_environment", Mock(return_value=None))
    qualify = Mock(return_value=0)
    monkeypatch.setattr(evidence, "qualify", qualify)
    argv = ["forge-ci", "--repo", str(repo), "validate", "--plain", "--profile", "release"]
    monkeypatch.setattr(sys, "argv", argv + ([flag] if flag else []))
    assert cli.main() == 0
    qualify.assert_called_once()
    assert qualify.call_args.args[:2] == (repo, "example/project")
    assert qualify.call_args.kwargs["force"] is bool(flag)


def test_failed_refresh_blocks_reuse(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No stale receipt or ordinary stage result can hide a failed qualification."""
    monkeypatch.setattr(evidence, "environment_receipt", lambda *args: {"fingerprint": "abc"})
    name = "example/project"
    sha = evidence.checkout(repo)
    scope = f"{name}@{sha}"
    evidence.save({"repository": name, "revision": sha})
    original = evidence.latest("validation", scope)
    assert evidence.qualify(repo, name, lambda: 1, force=True) == 1
    assert evidence.latest("validation", scope) == original
    with pytest.raises(ValueError, match="interrupted or failed"):
        evidence.require_local(name, sha, root=repo)
    assert evidence.qualify(repo, name, lambda: 7) == 7
