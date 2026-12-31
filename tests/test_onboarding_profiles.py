"""Exercise ecosystem selection through both public onboarding entry points."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from forge_release.discovery import AmbiguousProfile, select_profile

ENGINE = "markisrt4/forge-devcore"
TARGETS = ("markisrt4/libMathForge", "markisrt4/libEarthForge")
PRODUCT = f'''name = "Product releases"
provider = "github"
owner = "markisrt4"
distribution = "{ENGINE}"
'''
REGISTRY = PRODUCT + 'registry = "repositories.toml"\n'


@pytest.fixture
def ecosystem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Model an engine and an overlapping user product profile without GitHub access."""
    for key in ("FORGE_PROFILE", "FORGE_CI_DIST_REPOSITORY", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    profiles = tmp_path / "forgemetalware/profiles"
    profiles.mkdir(parents=True)
    (profiles / "techforge-products.toml").write_text(PRODUCT)
    root = tmp_path / "central checkout"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", f"https://github.com/{ENGINE}.git"],
        cwd=root,
        check=True,
    )
    gh = tmp_path / "gh"
    gh.write_text("""#!/bin/sh
case "$2" in
    */branches/main) echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa ;;
    */contents?ref=*) echo '[{"name":"forge-ci.toml"}]' ;;
    */git/trees/*) echo '{"tree":[{"type":"blob","path":"forge-ci.toml"}]}' ;;
    */contents/forge-ci.toml*) printf '%s\\n' 'language="cpp"' '[native]' 'source_roots=["src"]' ;;
    repos/markisrt4/lib*Forge) echo '{"default_branch":"main","private":false}' ;;
    *) exit 1 ;;
esac
""")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    return root


@pytest.fixture(params=["installed", "module"])
def launcher(request: pytest.FixtureRequest) -> list[str]:
    """Invoke the installed console script and the interpreter's module dispatcher."""
    if request.param == "module":
        return [sys.executable, "-m", "forge_ci"]
    script = Path(sys.executable).with_name("forge-ci")
    executable = str(script) if script.is_file() else shutil.which("forge-ci")
    assert executable, "Install forge-ci in the quality environment before entry-point testing"
    return [executable]


def invoke(command: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a real CLI with redirected input and isolated provider responses."""
    return subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False
    )


def test_pilot_profiles(
    ecosystem: Path, launcher: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prefer the registry for onboarding and honor explicit selectors at both positions."""
    args = ["--repo", str(ecosystem), "onboard", *TARGETS, "--json", "--offline", str(ecosystem)]
    result = invoke([*launcher, *args])
    assert result.returncode == 0, (result.stderr, result.stdout)
    assert [p["ecosystem_profile"] for p in json.loads(result.stdout)] == ["techforge"] * 2
    monkeypatch.setenv("FORGE_PROFILE", "techforge-products")
    inherited = invoke([*launcher, *args])
    assert inherited.returncode == 0, inherited.stderr
    assert json.loads(inherited.stdout)[0]["ecosystem_profile"] == "techforge-products"
    monkeypatch.setenv("FORGE_PROFILE", "techforge")
    for options in (
        ["--profile", "techforge-products", *args],
        [*args, "--profile=techforge-products"],
    ):
        result = invoke([*launcher, *options])
        assert result.returncode == 0, (result.stderr, result.stdout)
        assert all(
            p["ecosystem_profile"] == "techforge-products" for p in json.loads(result.stdout)
        )
    assert not (ecosystem / "repositories.toml.onboarding").exists()


def test_ambiguous_retry(ecosystem: Path, launcher: list[str]) -> None:
    """The exact suggested preview commands must parse and run without prompting."""
    directory = ecosystem.parent / "forgemetalware/profiles"
    (directory / "second.toml").write_text(REGISTRY)
    result = invoke(
        [
            *launcher,
            f"--repo={ecosystem}",
            "onboard",
            *TARGETS,
            "--json",
            "--offline",
            str(ecosystem),
        ]
    )
    assert result.returncode == 2
    commands = json.loads(result.stdout)["error"].splitlines()[1:]
    assert len(commands) == 2
    for command in commands:
        argv = shlex.split(command)
        assert "--dry-run" in argv and "--apply" not in argv
        retried = invoke(argv)
        assert retried.returncode == 0, retried.stderr
        assert len(json.loads(retried.stdout)) == 2


def test_interactive_profile(ecosystem: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only operator input can break equal registry matches."""
    directory = ecosystem.parent / "forgemetalware/profiles"
    (directory / "second.toml").write_text(REGISTRY)
    with pytest.raises(AmbiguousProfile):
        select_profile(ENGINE, onboarding=TARGETS)
    monkeypatch.setattr("builtins.input", lambda prompt: "second")
    assert select_profile(ENGINE, onboarding=TARGETS, interactive=True)[0] == "second"
    monkeypatch.setattr("builtins.input", lambda prompt: "0")
    with pytest.raises(AmbiguousProfile):
        select_profile(ENGINE, onboarding=TARGETS, interactive=True)
    with pytest.raises(ValueError, match="owns all"):
        select_profile(ENGINE, "second", onboarding=("other/product",))
    with pytest.raises(AmbiguousProfile):
        select_profile(ENGINE)


def test_profile_help(launcher: list[str]) -> None:
    """Both entry points document the root and command selector forms."""
    for arguments in (["--help"], ["onboard", "--help"]):
        result = invoke([*launcher, *arguments])
        assert result.returncode == 0, result.stderr
        assert "--profile NAME" in " ".join(result.stdout.split())


def test_wrong_profile_stops_before_discovery(ecosystem: Path, launcher: list[str]) -> None:
    """An explicit unrelated GitHub profile must never be silently replaced."""
    result = invoke(
        [
            *launcher,
            "--profile=example",
            "--repo",
            str(ecosystem),
            "onboard",
            *TARGETS,
            "--json",
        ]
    )
    assert result.returncode == 2
    assert "does not match engine" in json.loads(result.stdout)["error"]
