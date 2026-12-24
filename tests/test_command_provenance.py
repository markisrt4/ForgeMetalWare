"""Report the actual command launcher and older runtime provenance."""

from pathlib import Path

import pytest

from forge_core.platform import command_provenance


def owned_command(home: Path, name: str, *, platform: bool) -> Path:
    local = home / ".local/bin"
    managed = home / ".local/share/forge-ci/commands"
    local.mkdir(parents=True, exist_ok=True)
    managed.mkdir(parents=True, exist_ok=True)
    pointer = managed / name
    marker = "# ForgeMetalWare platform\n" if platform else ""
    pointer.write_text(
        "#!/bin/sh\n# Forge CI managed command\n" + marker + "exit 99\n",
        encoding="utf-8",
    )
    pointer.chmod(0o755)
    (local / name).symlink_to(pointer)
    return pointer


def test_command_provenance_detects_legacy_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owned_command(tmp_path, "forge", platform=True)
    owned_command(tmp_path, "forge-ci", platform=False)
    owned_command(tmp_path, "forge-release", platform=False)
    metadata = (
        tmp_path
        / ".local/share/forge-ci/runtime/lib/python3.14/site-packages/forge_ci-0.11.1.dist-info"
    )
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: forge-ci\nVersion: 0.11.1\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PATH", str(tmp_path / ".local/bin"))

    report = command_provenance(tmp_path)
    assert report["forge"]["kind"] == "platform-dispatcher"
    for name in ("forge-ci", "forge-release"):
        assert report[name]["kind"] == "legacy-host-runtime"
        assert report[name]["host_version"] == "0.11.1"
        assert "bypasses" in report[name]["warning"]


def test_command_provenance_identifies_shadow_and_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owned_command(tmp_path, "forge", platform=True)
    owned_command(tmp_path, "forge-ci", platform=True)
    alternate = tmp_path / "other"
    alternate.mkdir()
    external = alternate / "forge-ci"
    external.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    external.chmod(0o755)
    monkeypatch.setenv("PATH", str(alternate) + ":" + str(tmp_path / ".local/bin"))

    report = command_provenance(tmp_path)
    assert report["forge"]["kind"] == "platform-dispatcher"
    assert report["forge-ci"]["kind"] == "path-shadowed"
    assert report["forge-ci"]["resolved"] == str(external)
    assert report["forge-release"]["kind"] == "missing"


def test_command_provenance_never_executes_or_replaces_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer = owned_command(tmp_path, "forge-release", platform=False)
    original = pointer.read_bytes()
    monkeypatch.setenv("PATH", str(tmp_path / ".local/bin"))

    report = command_provenance(tmp_path)
    assert report["forge-release"]["kind"] == "legacy-host-runtime"
    assert pointer.read_bytes() == original
    assert (tmp_path / ".local/bin/forge-release").is_symlink()
