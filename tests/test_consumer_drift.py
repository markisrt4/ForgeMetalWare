"""Exercise offline migration and the packaged consumer contract."""

import hashlib
import json
from pathlib import Path

import pytest

from forge_ci import consumer
from forge_core.platform import snapshot


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a clean shared checkout independent of host configuration."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("FORGE_PROFILE", "techforge")
    root = tmp_path / "demo"
    root.mkdir()
    consumer.migrate(root, apply=True)
    return root


def inventory(root: Path) -> dict[Path, tuple[int, bytes]]:
    """Include directories and permission changes in the read-only assertion."""
    return {p: (p.stat().st_mode, p.read_bytes() if p.is_file() else b"") for p in root.rglob("*")}


def test_clean(repo: Path) -> None:
    """Audit works without an installed platform or a local database."""
    before = inventory(repo.parent)
    assert not snapshot(readonly=True)["channels"]
    assert consumer.main(repo, ["audit", "--shared", "--json"]) == 0
    assert before == inventory(repo.parent)
    assert (repo / "ci/forge").is_file()
    for name in ("ci/dev_check.sh", "ci/open_pr.sh", "ci/setup_quality_env.sh"):
        assert not (repo / name).exists()


@pytest.mark.parametrize("kind", ["tampered", "missing", "mode", "mixed", "installer", "crlf"])
def test_drift(repo: Path, kind: str) -> None:
    """No audit or preview action can repair or overwrite drift."""
    path = repo / "ci/forge"
    if kind == "tampered":
        path.write_text("exit 0\n")
    elif kind == "missing":
        path.unlink()
    elif kind == "mode":
        path.chmod(0o744)
    elif kind == "crlf":
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    else:
        path = repo / ("ci/forge.lock" if kind == "mixed" else "scripts/install_forge_ci.sh")
        path.parent.mkdir(exist_ok=True)
        path.touch()
    before = inventory(repo.parent)
    for args in (["audit"], ["diff"], ["sync", "--dry-run"]):
        assert consumer.main(repo, args) == 1
    assert path.relative_to(repo).as_posix() in consumer.migrate(repo)
    assert before == inventory(repo.parent)
    consumer.migrate(repo, apply=True)
    if kind == "missing":
        assert not consumer.migrate(repo)
    else:
        assert before == inventory(repo.parent)


def test_optional_alias(repo: Path) -> None:
    """Existing canonical aliases remain valid but are never recreated."""
    name = "ci/dev_check.sh"
    path = repo / name
    path.write_text(consumer.shared_files(repo)[name])
    path.chmod(0o755)
    assert not consumer.migrate(repo)
    path.unlink()
    assert not consumer.migrate(repo, apply=True)
    assert not path.exists()


def test_custom(repo: Path) -> None:
    """Custom hooks remain data even when they name a nonexistent program."""
    config = repo / "forge-ci.toml"
    config.write_text(config.read_text() + 'validate = [["never-execute", "--local"]]\n')
    release = consumer.tool_version()
    series = release.rsplit(".", 1)[0]
    (repo / "forge.toml").write_text(f'[platform]\nminimum = "{series}.0"\nmaximum = "{release}"\n')
    assert not consumer.migrate(repo)
    alias = repo / "ci/open_pr.sh"
    alias.write_text("custom")
    alias.chmod(0o755)
    assert "custom" in consumer.migrate(repo, diff=True)["ci/open_pr.sh"]
    consumer.migrate(repo, apply=True)
    assert alias.read_text() == "custom"


@pytest.mark.parametrize(
    ("file", "text"),
    [
        ("forge.toml", '[platform]\nexact="0.10.0"'),
        ("forge.toml", '[platform]\nchannel="other"'),
        (
            "forge-ci.toml",
            'schema_version=1\npolicy_version=1\nlanguage="python"\n[quality]\nstages=["test"]',
        ),
        ("forge-ci.toml", 'schema_version=1\nlanguage="python"\n[consumer]\nsetup=["cmd"]'),
    ],
)
def test_semantics(repo: Path, file: str, text: str) -> None:
    """Reject contract and policy violations without byte-pinning local settings."""
    (repo / file).write_text(text)
    assert file in consumer.migrate(repo)


def test_exempt(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An exemption never covers another revision, mode or the main launcher."""
    path = repo / "ci/dev_check.sh"
    path.write_text("custom")
    path.chmod(0o755)
    exception = {
        "path": "ci/dev_check.sh",
        "owner": "build",
        "reason": "local gate",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "release": consumer.tool_version(),
        "expires": "2099-01-01",
    }
    monkeypatch.setattr(
        consumer,
        "profile",
        lambda: {"repositories": {"demo": {"consumer_exceptions": [exception]}}},
    )
    assert not consumer.migrate(repo)
    path.chmod(0o644)
    assert "ci/dev_check.sh" in consumer.migrate(repo)
    path.chmod(0o755)
    path.write_text("other")
    assert "ci/dev_check.sh" in consumer.migrate(repo)
    for key, value in (("path", "ci/forge"), ("expires", "2001-01-01"), ("release", "0.1.0")):
        old = exception[key]
        exception[key] = value
        with pytest.raises(ValueError, match="exception"):
            consumer.migrate(repo)
        exception[key] = old


def test_unsafe(repo: Path) -> None:
    """Refuse parent symlinks even for retired files."""
    (repo / "scripts").symlink_to(repo.parent, target_is_directory=True)
    assert consumer.main(repo, ["audit"]) == 1


def test_locked(tmp_path: Path) -> None:
    """Legacy verification still requires the independent digest and lock."""
    (tmp_path / "forge-ci.toml").write_text('schema_version=1\nlanguage="python"\n')
    pin = ["--version", "0.12.2", "--distribution", "example/tool", "--manifest-sha256", "a" * 64]
    assert consumer.main(tmp_path, ["sync", "--locked", *pin]) == 0
    assert consumer.main(tmp_path, ["audit", "--locked", *pin]) == 0
    assert consumer.main(tmp_path, ["audit", "--locked", *pin[:-1], "b" * 64]) == 1
    assert "FORGE_CI_MANIFEST_SHA256" in (tmp_path / "scripts/install_forge_ci.sh").read_text()
    assert consumer.main(tmp_path, ["audit", "--shared"]) == 1


def test_release_binding(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject unsupported or stale release data before creating files."""
    monkeypatch.setattr(consumer, "tool_version", lambda: "9.9.9")
    with pytest.raises(ValueError, match="manifest"):
        consumer.migrate(repo)


def test_ecosystem(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Collect both clean and missing siblings in the existing JSON report."""
    hub = repo.parent / "hub"
    hub.mkdir()
    (hub / "repositories.toml").write_text("[repositories.demo]\n[repositories.missing]\n")
    assert consumer.main(hub, ["audit", "--ecosystem", "--shared", "--json"]) == 1
    rows = json.loads(capsys.readouterr().out)
    assert rows["demo"] == {} and "error" in rows["missing"]


def test_mixed_preflight(repo: Path) -> None:
    """Do not partially enroll a locked checkout or provision over a custom gate."""
    from forge_ci.platform import main

    (repo / "ci/forge.lock").touch()
    (repo / "ci/forge").unlink()
    before = inventory(repo)
    assert consumer.main(repo, ["sync", "--shared"]) == 1
    assert main(["init", "--repo", str(repo), "--provision"]) == 2
    assert inventory(repo) == before


def test_database_is_not_created(repo: Path) -> None:
    """Quiet consumer dispatch must also avoid a writable runtime snapshot."""
    from forge_ci.platform import launch

    with pytest.raises(ValueError, match="No installed platform"):
        launch("forge-ci", ["--quiet", "--repo", str(repo), "consumer", "audit"])
    assert not (repo.parent / "data").exists()


@pytest.fixture
def locked_consumer(tmp_path, monkeypatch):
    from unittest.mock import Mock

    lock = tmp_path / "ci/forge.lock"
    lock.parent.mkdir()
    lock.write_text(consumer.render_lock("example/tool", "0.12.9", "a" * 64))
    lock.chmod(0o640)
    verify = Mock()
    monkeypatch.setattr("forge_release.onboarding_release.verify_release", verify)
    args = ["upgrade", "--locked", "--version", "0.12.10", "--manifest-sha256", "b" * 64]
    return tmp_path, lock, args, verify


def test_verified_upgrade_and_recovery(locked_consumer):
    root, lock, args, verify = locked_consumer
    original = lock.read_bytes()
    assert consumer.main(root, [*args, "--dry-run"]) == 0
    verify.assert_called_once_with("example/tool", "0.12.10", manifest="b" * 64)
    assert lock.read_bytes() == original and list(lock.parent.iterdir()) == [lock]
    assert consumer.main(root, args) == 0
    assert lock.read_text() == consumer.render_lock("example/tool", "0.12.10", "b" * 64)
    assert lock.stat().st_mode & 0o777 == 0o640
    assert (root / "ci/forge.lock.0.12.9.bak").read_bytes() == original
    assert consumer.main(root, args) == 0
    assert verify.call_count == 3


@pytest.mark.parametrize("change", ["downgrade", "digest", "repository", "link", "tamper"])
def test_upgrade_guards(locked_consumer, change):
    root, lock, args, verify = locked_consumer
    original = lock.read_bytes()
    if change == "downgrade":
        args[3] = "0.12.8"
    elif change == "digest":
        args[3] = "0.12.9"
    elif change == "repository":
        args.extend(["--distribution", "other/tool"])
    elif change == "link":
        lock.rename(root / "other")
        lock.symlink_to(root / "other")
    else:
        verify.side_effect = ValueError("artifact mismatch")
    assert consumer.main(root, args) == 1
    assert lock.read_bytes() == original
    assert verify.call_count == int(change == "tamper")


def test_upgrade_preserves_concurrent_change(locked_consumer):
    root, lock, args, verify = locked_consumer
    verify.side_effect = lambda *a, **kw: lock.write_bytes(b"external change")
    assert consumer.main(root, args) == 1
    assert lock.read_bytes() == b"external change"


def test_upgrade_replace_failure(locked_consumer, monkeypatch):
    from unittest.mock import Mock

    root, lock, args, _ = locked_consumer
    original = lock.read_bytes()
    monkeypatch.setattr("forge_ci.consumer_filesystem.os.replace", Mock(side_effect=OSError()))
    assert consumer.main(root, args) == 1
    assert lock.read_bytes() == original and list(lock.parent.iterdir()) == [lock]


@pytest.mark.parametrize("action", ["inventory", "status", "diff"])
def test_read_only_ecosystem(repo: Path, action: str, capsys: pytest.CaptureFixture[str]) -> None:
    hub = repo.parent / "hub"
    hub.mkdir()
    (hub / "repositories.toml").write_text("[repositories.demo]\n")
    before = inventory(repo)
    assert consumer.main(hub, [action, "--ecosystem", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"demo": {}}
    assert inventory(repo) == before
    with pytest.raises(SystemExit):
        consumer.main(hub, ["sync", "--ecosystem"])


def test_inspection_redacts_errors(repo: Path, monkeypatch, capsys) -> None:
    def fail(*args, **kwargs):
        raise ValueError("token=private-value")

    monkeypatch.setattr(consumer, "migrate", fail)
    assert consumer.main(repo, ["status", "--json"]) == 1
    assert "private-value" not in capsys.readouterr().out


def test_locked_inventory(locked_consumer, capsys) -> None:
    root, lock, _, verify = locked_consumer
    before = lock.read_bytes()
    assert consumer.main(root, ["inventory", "--json"]) == 1  # Missing managed files.
    assert json.loads(capsys.readouterr().out)[root.name]["pin.repository"] == "example/tool"
    assert lock.read_bytes() == before
    verify.assert_not_called()
