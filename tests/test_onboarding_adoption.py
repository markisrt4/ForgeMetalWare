"""Guard existing consumer adoption and rollback without running consumer code."""

from contextlib import ExitStack
from pathlib import Path

import pytest

from forge_ci import consumer, onboarding_adoption
from forge_ci.onboarding_templates import consumer_files, render_lock


@pytest.fixture
def files(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Use a synthetic trusted release and checkout."""
    monkeypatch.setattr(onboarding_adoption, "verify_checkout", lambda *args: None)
    monkeypatch.setattr(consumer, "_verify", lambda *args: None)
    return consumer_files("src", "interfaces", "owner/dist", "1.2.3", manifest="a" * 64)


def test_adopt_rollback(tmp_path: Path, files: dict[str, str]) -> None:
    """Restore an upgraded lock, instructions, modes and created directories."""
    lock = tmp_path / "ci/forge.lock"
    lock.parent.mkdir()
    lock.write_text(render_lock("owner/dist", "1.2.2", "b" * 64))
    original = lock.read_bytes()
    agents = tmp_path / "AGENTS.md"
    agents.write_bytes(b"Local rules\r\n")
    agents.chmod(0o640)
    workflow = tmp_path / ".github/workflows/forge-quality.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("custom")
    args = tmp_path, "owner/lib", "revision", files
    assert onboarding_adoption.adopt(*args)["AGENTS.md"] == "update"
    assert lock.read_bytes() == original
    with ExitStack() as rollback:
        onboarding_adoption.adopt(*args, transaction=rollback)
        assert lock.read_text() == files["ci/forge.lock"]
        assert agents.read_bytes().startswith(b"Local rules\r\n<!-- BEGIN")
        assert workflow.read_text() == "custom"
    assert agents.read_bytes() == b"Local rules\r\n"
    assert agents.stat().st_mode & 0o777 == 0o640
    assert lock.read_bytes() == original
    assert list(lock.parent.iterdir()) == [lock]
    assert not (tmp_path / "scripts").exists()


def test_unknown_installer(tmp_path: Path, files: dict[str, str]) -> None:
    """An embedded version string alone never authorizes replacement."""
    installer = tmp_path / onboarding_adoption.INSTALLER
    installer.parent.mkdir()
    installer.write_text("version=0.12.7\n")
    installer.chmod(0o755)
    with pytest.raises(ValueError, match="legacy installer"), ExitStack() as rollback:
        onboarding_adoption.adopt(tmp_path, "owner/lib", "revision", files, transaction=rollback)
    assert installer.read_text() == "version=0.12.7\n"
    assert not (tmp_path / "ci").exists()


@pytest.mark.parametrize("mode", [0o700, 0o750, 0o755])
def test_known_legacy(
    tmp_path: Path, files: dict[str, str], monkeypatch: pytest.MonkeyPatch, mode: int
) -> None:
    """Only replace reviewed bytes and keep existing project policy."""
    import hashlib

    installer = tmp_path / onboarding_adoption.INSTALLER
    installer.parent.mkdir()
    installer.write_bytes(b"legacy")
    installer.chmod(mode)
    monkeypatch.setattr(onboarding_adoption, "INLINE", hashlib.sha256(b"legacy").hexdigest())
    policy = tmp_path / "forge-ci.toml"
    policy.write_text(files["forge-ci.toml"] + "\n# project rules\n")
    with ExitStack() as rollback:
        onboarding_adoption.adopt(tmp_path, "owner/lib", "revision", files, transaction=rollback)
        assert installer.read_text() == files[onboarding_adoption.INSTALLER]
        assert policy.read_text().endswith("# project rules\n")
    assert installer.read_bytes() == b"legacy"


@pytest.mark.parametrize("mode", [0o600, 0o720, 0o702, 0o4755])
def test_unsafe_installer_mode(tmp_path: Path, files: dict[str, str], mode: int) -> None:
    """Reject non-executable, writable or privileged installers before migration."""
    installer = tmp_path / onboarding_adoption.INSTALLER
    installer.parent.mkdir()
    installer.write_bytes(b"legacy")
    installer.chmod(mode)
    with pytest.raises(ValueError, match="Unsafe installer permissions"):
        onboarding_adoption.adopt(tmp_path, "owner/lib", "revision", files)
