"""Exercise user-local CLI registration without touching the real home directory."""

import os
import shutil
import subprocess
from importlib.metadata import EntryPoint
from types import SimpleNamespace

import pytest

from forge_ci import register_commands

COMMANDS = ("forge-ci", "forge-clipboard", "forge-example")
FRESH_PATH = os.defpath


@pytest.fixture
def quality_scripts(monkeypatch, tmp_path):
    """Create fake entry points that check inherited PATH and forward arguments."""
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("ZDOTDIR", raising=False)
    entries = [EntryPoint(name, "forge_ci.cli:main", "console_scripts") for name in COMMANDS]
    monkeypatch.setattr(
        register_commands,
        "distribution",
        lambda _: SimpleNamespace(entry_points=entries),
    )

    def create(directory):
        scripts = directory / ".venv-quality/bin"
        scripts.mkdir(parents=True)
        for name in COMMANDS:
            command = scripts / name
            command.write_text(
                "#!/bin/sh\n"
                'test "$PATH" != "${PATH#"$(dirname "$0"):"}" || exit 17\n'
                'test -z "${VIRTUAL_ENV:-}" || exit 18\n'
                'printf "%s %s\\n" "$0" "$1"\n'
            )
            command.chmod(0o755)
        return scripts

    return create


@pytest.mark.parametrize(
    ("shell", "flags", "termux"),
    [
        ("bash", "-ic", False),
        ("bash", "-lc", False),
        ("bash", "-ic", True),
        ("zsh", "-ic", False),
        ("zsh", "-lc", False),
    ],
)
def test_fresh_shell_uses_quality_environment(
    monkeypatch, tmp_path, quality_scripts, shell, flags, termux
):
    """Discover and execute every entry point without activating the venv."""
    executable = shutil.which(shell)
    if executable is None:
        pytest.skip(f"{shell} is unavailable")
    home = tmp_path / "home"
    home.mkdir()
    scripts = quality_scripts(tmp_path / "project with spaces")
    monkeypatch.setenv("SHELL", executable)
    env = {"HOME": str(home), "PATH": FRESH_PATH, "SHELL": executable}
    if termux:
        # Simulate Termux's prefix and leave the rest of the environment empty.
        env["TERMUX_VERSION"] = "test"
        prefix = tmp_path / "termux/usr/bin"
        prefix.mkdir(parents=True)
        (prefix / "sh").symlink_to(shutil.which("sh"))
        monkeypatch.setenv("PATH", f"{prefix}:{FRESH_PATH}")
        monkeypatch.setenv("SHELL", str(prefix / "bash"))
        assert register_commands.register_commands(home, scripts)
        assert (
            (home / ".local/share/forge-ci/commands/forge-ci")
            .read_text()
            .startswith(f"#!{prefix}/sh\n")
        )
    else:
        assert register_commands.register_commands(home, scripts)

    for name in COMMANDS:
        result = subprocess.run(
            [executable, flags, f'command -v {name}; {name} "argument with spaces"'],
            cwd=home,
            env=env,
            check=True,
            start_new_session=True,
            capture_output=True,
            text=True,
        )
        assert result.stdout.splitlines()[-2:] == [
            str(home / ".local/bin" / name),
            f"{scripts / name} argument with spaces",
        ]


def test_upgrade_repairs_owned_links_and_keeps_unrelated_commands(
    monkeypatch, tmp_path, quality_scripts
):
    """Refresh the installed target and preserve files and unrelated symlinks."""
    monkeypatch.setenv("SHELL", "/bin/bash")
    home = tmp_path / "home"
    local_bin = home / ".local/bin"
    local_bin.mkdir(parents=True)
    profile = home / ".bash_profile"
    profile.write_text("# Existing settings\n")
    initial = quality_scripts(tmp_path / "initial")
    upgraded = quality_scripts(tmp_path / "upgraded")
    existing_command = local_bin / "forge-clipboard"
    existing_command.write_text("user-owned command")
    other = local_bin / "forge-example"
    other.symlink_to(tmp_path / "another application")
    forge = local_bin / "forge-ci"
    forge.symlink_to(tmp_path / "old/.venv-quality/bin/forge-ci")

    assert not register_commands.register_commands(home, initial)
    launcher = forge.resolve()
    assert str(initial) in launcher.read_text()
    assert not register_commands.register_commands(home, upgraded)
    assert forge.resolve() == launcher
    assert str(upgraded) in launcher.read_text()
    assert existing_command.read_text() == "user-owned command"
    assert other.readlink() == tmp_path / "another application"
    assert profile.read_text().startswith("# Existing settings\n")
    assert not (home / ".profile").exists()

    previous_inode = launcher.stat().st_ino
    assert not register_commands.register_commands(home, upgraded)
    assert launcher.stat().st_ino == previous_inode
    for startup in (profile, home / ".bashrc"):
        assert startup.read_text().count(register_commands.PATH_MARKER) == 1

    launcher.unlink()
    assert forge.is_symlink() and not forge.exists()
    assert not register_commands.register_commands(home, upgraded)
    assert forge.exists()


def test_path_guard_keeps_existing_local_bin_entry(monkeypatch, tmp_path, quality_scripts):
    """Leave PATH ordering intact when the startup files already add local bin."""
    monkeypatch.setenv("SHELL", "/bin/bash")
    home = tmp_path / "home"
    assert register_commands.register_commands(home, quality_scripts(tmp_path / "project"))
    path = f"{FRESH_PATH}:{home / '.local/bin'}"
    result = subprocess.run(
        ["bash", "-ic", 'printf "%s\\n" "$PATH"'],
        env={"HOME": str(home), "PATH": path},
        check=True,
        start_new_session=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.splitlines()[-1] == path


def test_migrate_consumer_pointer_to_host(monkeypatch, tmp_path, quality_scripts):
    """Replace a managed consumer pointer without changing its public link."""
    monkeypatch.setenv("SHELL", "/bin/bash")
    home = tmp_path / "home"
    consumer = quality_scripts(tmp_path / "consumer")
    staged = quality_scripts(tmp_path / "host")
    runtime = home / ".local/share/forge-ci/runtime"
    runtime.parent.mkdir(parents=True)
    staged.parent.rename(runtime)
    assert register_commands.register_commands(home, consumer)
    launcher = home / ".local/bin/forge-ci"
    pointer = launcher.resolve()
    assert register_commands.register_commands(home, runtime / "bin")
    assert launcher.resolve() == pointer
    assert str(runtime / "bin") in pointer.read_text()
    assert str(consumer) not in pointer.read_text()


def test_migrate_live_legacy_links(monkeypatch, tmp_path, quality_scripts):
    """Migrate a pip-generated Forge script but preserve unrelated live links."""
    monkeypatch.setenv("SHELL", "/bin/bash")
    home = tmp_path / "home"
    local_bin = home / ".local/bin"
    local_bin.mkdir(parents=True)
    consumer = quality_scripts(tmp_path / "consumer")
    host = quality_scripts(tmp_path / "host")
    legacy = consumer / "forge-ci"
    legacy.write_text(
        f"#!{consumer}/python\nimport sys\nfrom forge_ci.cli import main\nsys.exit(main())\n"
    )
    public = local_bin / "forge-ci"
    public.symlink_to(legacy)
    unrelated = local_bin / "forge-clipboard"
    unrelated.symlink_to(consumer / "forge-clipboard")

    assert not register_commands.register_commands(home, host)
    assert str(host) in public.resolve().read_text()
    assert unrelated.readlink() == consumer / "forge-clipboard"
    assert legacy.exists()
    assert not register_commands.register_commands(home, host)


def test_registration_conflict_returns_failure(monkeypatch, tmp_path):
    """Do not report a successful installation when registration is incomplete."""
    monkeypatch.setattr(register_commands.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
        register_commands.sys,
        "prefix",
        str(tmp_path / ".local/share/forge-ci/runtime"),
    )
    monkeypatch.setattr(register_commands, "register_commands", lambda *_: False)
    assert register_commands.main() == 1


def test_migrate_legacy_host_venv(monkeypatch, tmp_path, quality_scripts):
    """Recognize the old host venv without replacing unrelated entry points."""
    monkeypatch.setenv("SHELL", "/bin/bash")
    home = tmp_path / "home"
    local_bin = home / ".local/bin"
    local_bin.mkdir(parents=True)
    legacy = home / ".local/share/forge-ci/venv/bin"
    legacy.mkdir(parents=True)
    clipboard = legacy / "forge-clipboard"
    clipboard.write_text(f"#!{legacy}/python3\nfrom forge_ci.clipboard import main\nmain()\n")
    public = local_bin / "forge-clipboard"
    public.symlink_to(clipboard)
    unrelated = legacy / "forge-example"
    unrelated.write_text("#!/bin/sh\necho unrelated\n")
    other = local_bin / "forge-example"
    other.symlink_to(unrelated)
    host = quality_scripts(tmp_path / "host")

    assert not register_commands.register_commands(home, host)
    assert public.readlink() == home / ".local/share/forge-ci/commands/forge-clipboard"
    assert other.readlink() == unrelated
    assert clipboard.exists()


def test_forge_ci_launcher_prefers_requested_repository(tmp_path, quality_scripts):
    home = tmp_path / "home"
    fallback = quality_scripts(tmp_path / "last-registered")
    project = tmp_path / "checkout"
    target = quality_scripts(project)
    (project / "forge-ci.toml").touch()
    assert register_commands.register_commands(home, fallback)

    result = subprocess.run(
        [str(home / ".local/bin/forge-ci"), "--repo", str(project), "validate"],
        cwd=tmp_path,
        env={"PATH": FRESH_PATH},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == f"{target / 'forge-ci'} --repo"
