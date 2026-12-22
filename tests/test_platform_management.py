"""Platform installation, profile isolation and migration contracts."""

import hashlib
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_ci.consumer import migrate, shared_files
from forge_ci.platform import install
from forge_core.ecosystem import compatible, contract, profile, requirements
from forge_core.platform import activate, database, diagnostics, resolve, runtime_digest, snapshot


@pytest.fixture
def user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep all installer and profile state in a disposable user namespace."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("FORGE_PROFILE", raising=False)
    return tmp_path


def test_activation_isolation(user: Path) -> None:
    """Rollback does not modify a previously resolved runtime or another channel."""
    for number in ("0.12.2", "0.12.3"):
        runtime = user / number
        (runtime / "bin").mkdir(parents=True)
        (runtime / "bin/forge").touch()
        with closing(database()) as db, db:
            db.execute("INSERT INTO integrity VALUES(?,?)", (number, runtime_digest(runtime)))
            db.execute("INSERT INTO runtime VALUES(?,?,?,?)", (number, "f" * 64, str(runtime), ""))
    activate("stable", "0.12.2")
    saved = resolve(snapshot(), requirements())
    activate("candidate", "0.12.3")
    with pytest.raises(ValueError):
        activate("stable", "0.12.3", expected="invalid")
    assert snapshot()["channels"]["stable"] == "0.12.2"
    activate("stable", "0.12.3")
    assert saved["version"] == "0.12.2"
    assert activate("stable") == "0.12.2"
    assert resolve(snapshot(), requirements({"exact": "0.12.3"}))["version"] == "0.12.3"
    assert snapshot()["channels"]["candidate"] == "0.12.3"
    (user / "0.12.3/bin/forge").write_text("unexpected")
    with pytest.raises(ValueError, match="integrity"):
        activate("stable", "0.12.3")


def test_bad_wheel_never_runs(user: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject missing assets, untrusted manifests and corrupted wheels before pip."""
    runner = Mock()
    monkeypatch.setattr("forge_ci.platform.subprocess.run", runner)
    with pytest.raises(ValueError):
        install(user, "0.12.2", "0" * 64, True)
    names = ("bootstrap_quality.sh", "forge_ci-0.12.2-py3-none-any.whl")
    for name in names:
        (user / name).write_bytes(b"fixture")
    checksum = hashlib.sha256(b"fixture").hexdigest()
    manifest = "".join(f"{checksum}  {name}\n" for name in names).encode()
    (user / "SHA256SUMS").write_bytes(manifest)
    with pytest.raises(ValueError, match="Manifest"):
        install(user, "0.12.2", "0" * 64, True)
    (user / names[1]).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="checksum"):
        install(user, "0.12.2", hashlib.sha256(manifest).hexdigest(), True)
    runner.assert_not_called()
    assert snapshot()["channels"] == {}


def test_profiles_and_bounds(user: Path) -> None:
    """Generic projects do not inherit a hosted distribution."""
    assert "owner" not in profile()
    assert profile("example")["owner"] == "example"
    assert profile("techforge")["registry"] == "repositories.toml"
    (user / "forge.toml").write_text('[platform]\nmaximum = "0.12.3"\n')
    limits = contract(user, profile())
    assert compatible("0.12.3", limits)
    assert not compatible("0.12.4", limits)
    with pytest.raises(ValueError):
        requirements(limits, {"exact": "0.12.1"})
    with pytest.raises(ValueError):
        requirements({"exact": "1.0.0"}, {"exact": "2.0.0"})


@pytest.mark.parametrize(
    ("marker", "language"), [("CMakeLists.txt", "cpp"), ("pyproject.toml", "python")]
)
def test_preview(user: Path, marker: str, language: str) -> None:
    """Never overwrite a consumer hook or application environment."""
    (user / marker).touch()
    (user / "ci").mkdir()
    custom = user / "ci/forge"
    custom.write_text("custom hook")
    (user / "ci/forge.lock").touch()
    assert "ci/forge.lock" in diagnostics(user)["legacy"]
    proposal = migrate(user, diff=True)
    assert "forge.toml" in proposal and not (user / "forge.toml").exists()
    assert f'language = "{language}"' in shared_files(user)["forge-ci.toml"]
    migrate(user, apply=True)
    assert custom.read_text() == "custom hook"
    assert not (user / ".venv").exists()


def test_shared_consumer_native_extras(user: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the existing native adapter before installing selected Termux extras."""
    from forge_ci.consumer import setup

    (user / "forge-ci.toml").write_text(
        'language = "python"\nprofile = "library"\n[consumer]\nextras = ["radar"]\n'
    )
    (user / "pyproject.toml").write_text(
        '[project]\n[project.optional-dependencies]\nradar = ["Pillow>=12"]\n'
    )
    monkeypatch.setenv("FORGE_PROJECT_PYTHON", "/project/bin/python")
    monkeypatch.setattr("forge_ci.environment.is_termux", lambda: True)
    runner = Mock()
    monkeypatch.setattr("forge_ci.consumer.subprocess.run", runner)
    assert setup(user) == 0
    assert runner.call_count == 2
    native, install = runner.call_args_list
    assert native.args[0][:4] == [
        "/project/bin/python",
        "-I",
        "-m",
        "forge_ci.native_packages",
    ]
    assert native.args[0][-1] == "pillow"
    assert install.args[0][-2:] == ["--extra", "radar"]
    assert str(native.args[0][4]) in install.kwargs["env"]["PIP_CONSTRAINT"]


def test_shared_consumer_requires_explicit_extras(
    user: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not silently omit optional feature dependencies during provisioning."""
    from forge_ci.consumer import setup

    config = user / "forge-ci.toml"
    config.write_text('language = "python"\nprofile = "library"\n')
    (user / "pyproject.toml").write_text(
        '[project]\n[project.optional-dependencies]\nradar = ["Pillow>=12"]\n'
    )
    runner = Mock()
    monkeypatch.setattr("forge_ci.consumer.subprocess.run", runner)
    with pytest.raises(ValueError, match="Available: radar"):
        setup(user)
    runner.assert_not_called()
    config.write_text(config.read_text() + '\n[consumer]\nextras = ["unknown"]\n')
    with pytest.raises(ValueError, match="Unknown consumer extras"):
        setup(user)
    runner.assert_not_called()
