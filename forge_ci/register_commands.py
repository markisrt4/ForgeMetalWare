"""Expose the installed Forge CI console scripts to the user's shell."""

import fcntl
import os
import re
import shlex
import shutil
import sys
import tempfile
from importlib.metadata import distribution
from pathlib import Path

LAUNCHER_MARKER = "# Forge CI managed command"
PATH_MARKER = "# Forge CI user-local PATH"
POSIX_PATH = """case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) export PATH="$HOME/.local/bin${PATH:+:$PATH}" ;;
esac
"""
FISH_PATH = """if not contains -- "$HOME/.local/bin" $PATH
    set -gx PATH "$HOME/.local/bin" $PATH
end
"""


def startup_files(home: Path) -> tuple[list[Path], str]:
    """Find the files read by fresh interactive and login shells."""
    shell = Path(os.environ.get("SHELL") or "bash").name
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    if shell == "fish":
        return [config / "fish/config.fish"], FISH_PATH
    if shell == "zsh":
        dotdir = Path(os.environ.get("ZDOTDIR") or home)
        return [dotdir / ".zprofile", dotdir / ".zshrc"], POSIX_PATH
    if shell == "bash":
        login = next(
            (home / name for name in (".bash_profile", ".bash_login") if (home / name).is_file()),
            home / ".profile",
        )
        return [login, home / ".bashrc"], POSIX_PATH
    return [home / ".profile"], POSIX_PATH


def configure_path(profile: Path, snippet: str) -> None:
    """Append a guard while preserving the existing startup file contents."""
    profile.parent.mkdir(parents=True, exist_ok=True)
    if (profile.exists() or profile.is_symlink()) and not profile.is_file():
        raise OSError(f"Cannot configure PATH in {profile}")
    with profile.open("a+b") as stream:
        stream.seek(0)
        if PATH_MARKER.encode() not in stream.read().splitlines():
            stream.write(f"\n{PATH_MARKER}\n{snippet}".encode())


def stale_environment_link(destination: Path, home: Path | None = None) -> bool:
    """Recognize legacy quality-venv links without replacing unrelated commands."""
    if not destination.is_symlink():
        return False
    target = Path(os.readlink(destination))
    legacy_host = (home or Path.home()) / ".local/share/forge-ci/venv/bin"
    host_link = target == legacy_host / destination.name
    quality_link = target.parts[-3:] == (".venv-quality", "bin", destination.name)
    if not host_link and not quality_link:
        return False
    if not destination.exists():
        return quality_link
    if not destination.is_file() or target.is_symlink():
        return False
    try:
        with destination.open("rb") as stream:
            header = stream.read(4096)
    except OSError:
        return False
    return header.startswith(b"#!") and any(
        line.startswith((b"from forge_ci.", b"from forge_audit."))
        and line.endswith(b" import main")
        for line in header.splitlines()
    )


def _launcher(shell: str, scripts: Path, name: str) -> str:
    prefix = f"#!{shell}\n{LAUNCHER_MARKER}\n"
    if name == "forge-ci":
        prefix += """repo=.
case "${1:-}" in
    --repo) repo=${2:-.} ;;
    --repo=*) repo=${1#--repo=} ;;
esac
action=${1:-}
case "$action" in
    --repo) action=${3:-} ;;
    --repo=*) action=${2:-} ;;
esac
case "$action" in
    --version|-V|version|init|policy-preflight|consumer) offline=1 ;;
    *) offline=0 ;;
esac
if [ "$offline" = 0 ] && [ -f "$repo/forge-ci.toml" ]; then
    repo=$(cd -- "$repo" && pwd -P) || exit
    target="$repo/.venv-quality/bin/forge-ci"
    if [ -L "$repo/.venv-quality" ] || [ ! -x "$target" ]; then
        printf '%s\\n' "Set up the quality environment in $repo before running Forge CI." >&2
        exit 1
    fi
    unset PYTHONPATH PYTHONHOME VIRTUAL_ENV
    export PATH="$repo/.venv-quality/bin${PATH:+:$PATH}"
    exec "$target" "$@"
fi
"""
    return (
        prefix
        + f'export PATH={shlex.quote(str(scripts))}"${{PATH:+:$PATH}}"\n'
        + f'exec {shlex.quote(str(scripts / name))} "$@"\n'
    )


def register_commands(home: Path, scripts: Path, *, platform: bool = False) -> bool:
    """Register Forge CI's entry points and report whether every name is usable."""
    local_bin = home / ".local/bin"
    managed = home / ".local/share/forge-ci/commands"
    shell = shutil.which("sh")
    if shell is None:
        raise OSError("Forge CI command registration requires a POSIX shell")
    entries = [
        entry.name
        for entry in distribution("forge-ci").entry_points
        if entry.group == "console_scripts"
    ]
    if not entries or any(
        not re.fullmatch(r"forge(?:-[a-z0-9-]+)?", name)
        or not (scripts / name).is_file()
        or not os.access(scripts / name, os.X_OK)
        for name in entries
    ):
        raise OSError("Forge CI console scripts are missing from the runtime environment")

    local_bin.mkdir(parents=True, exist_ok=True)
    managed.mkdir(parents=True, exist_ok=True)
    available = True
    with (managed / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for name in entries:
            destination = local_bin / name
            pointer = managed / name
            target = scripts / name
            launcher = _launcher(shell, scripts, name)
            if platform:
                launcher = (
                    f"#!{shell}\n{LAUNCHER_MARKER}\n# ForgeMetalWare platform\n"
                    f'exec {shlex.quote(str(scripts / "python"))} -I -m forge_ci.platform {name} "$@"\n'
                )
            existing = None
            if pointer.exists() or pointer.is_symlink():
                if pointer.is_file() and not pointer.is_symlink():
                    existing = pointer.read_bytes()
                if existing is None or LAUNCHER_MARKER.encode() not in existing.splitlines()[:2]:
                    print(
                        f"Forge CI left existing file in place: {pointer}",
                        file=sys.stderr,
                    )
                    available = False
                    continue
            if not platform and existing and b"# ForgeMetalWare platform" in existing:
                continue
            owned = destination.is_symlink() and Path(os.readlink(destination)) in {
                pointer,
                target,
            }
            stale = stale_environment_link(destination, home)
            if not owned and not stale and (destination.exists() or destination.is_symlink()):
                print(
                    f"Forge CI left existing command in place: {destination}",
                    file=sys.stderr,
                )
                available = False
                continue
            if platform:
                # The initial dispatcher remains available to every installed version.
                # Retain original managed files for migration recovery.
                if existing is None or b"# ForgeMetalWare platform" not in existing:
                    if existing is not None:
                        backup = managed / (name + ".legacy")
                        if backup.exists() or backup.is_symlink():
                            raise OSError(f"Existing launcher backup {backup}")
                        pointer.rename(backup)
                    with pointer.open("x") as stream:
                        stream.write(launcher)
                pointer.chmod(0o755)
                if not owned or os.readlink(destination) != str(pointer):
                    if owned or stale:
                        backup = local_bin / (name + ".legacy")
                        if backup.exists() or backup.is_symlink():
                            raise OSError(f"Existing command backup {backup}")
                        destination.rename(backup)
                    destination.symlink_to(pointer)
                continue
            if existing != launcher.encode() or not os.access(pointer, os.X_OK):
                with tempfile.TemporaryDirectory(dir=managed) as work:
                    replacement = Path(work) / name
                    replacement.write_text(launcher)
                    replacement.chmod(0o755)
                    replacement.replace(pointer)
            if not owned or os.readlink(destination) != str(pointer):
                if owned or stale:
                    with tempfile.TemporaryDirectory(dir=local_bin) as work:
                        replacement = Path(work) / name
                        replacement.symlink_to(pointer)
                        replacement.replace(destination)
                else:
                    destination.symlink_to(pointer)

        profiles, snippet = startup_files(home)
        for profile in profiles:
            configure_path(profile, snippet)
    return available


def main() -> int:
    """Register only the dedicated host runtime executable entry points."""
    try:
        home = Path.home()
        runtime = home / ".local/share/forge-ci/runtime"
        if Path(sys.prefix).resolve() != runtime.resolve():
            print(
                "Register commands from the dedicated Forge CI host runtime.",
                file=sys.stderr,
            )
            return 1
        if not register_commands(home, runtime / "bin"):
            print(
                "Resolve the command conflicts and rerun bootstrap to register every CLI.",
                file=sys.stderr,
            )
            return 1
    except OSError as exc:
        print(f"Forge CI command registration failed: {exc}", file=sys.stderr)
        return 1
    print("Forge CI commands are available in ~/.local/bin. Open a new terminal to refresh PATH.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
