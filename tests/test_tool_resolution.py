"""Exercise real CLI entry points with a conflicting caller PATH."""

import os
import shutil
import subprocess
import venv
from pathlib import Path

import packaging
import pytest
import rich

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def quality_environment(tmp_path):
    """Create an isolated interpreter with controlled tools and a linked CLI."""
    quality = tmp_path / "quality"
    venv.EnvBuilder().create(quality)
    scripts = quality / "bin"
    python = scripts / "python"
    site = Path(
        subprocess.check_output(
            [
                python,
                "-I",
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ],
            text=True,
        ).strip()
    )
    (site / "forge-source.pth").write_text(f"{ROOT}\n")
    for module in (packaging, rich):
        source = Path(module.__file__).parent
        shutil.copytree(source, site / source.name)
    metadata = site / "rich-15.0.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: rich\nVersion: 15.0.0\n")
    for tool, version in (("mypy", "2.4.1"), ("pytest", "9.2.0")):
        (site / f"{tool}.py").write_text(f'print("{tool} {version}")\n')

    tool = scripts / "ruff"
    tool.write_text(
        '#!/bin/sh\nif [ "$1" = --version ]; then echo "ruff 0.17.6"; '
        'else printf "quality Ruff: %s\\n" "$1"; fi\n'
    )
    tool.chmod(0o755)
    system = tmp_path / "system"
    system.mkdir()
    conflict = system / "ruff"
    conflict.write_text('#!/bin/sh\necho "ruff 99.0.0"\nexit 17\n')
    conflict.chmod(0o755)
    cli = scripts / "forge-ci"
    cli.write_text(
        f"#!{python}\nfrom forge_ci.cli import main\nraise SystemExit(main())\n"
    )
    cli.chmod(0o755)
    link = tmp_path / "forge-ci"
    link.symlink_to(cli)
    env = {"PATH": os.pathsep.join((str(system), os.defpath))}
    return python, tool, link, env


@pytest.mark.parametrize("action", ["validate", "fix"])
def test_symlinked_cli_uses_quality_ruff_without_activation(
    tmp_path, quality_environment, action
):
    _, ruff, link, env = quality_environment
    (tmp_path / "pyproject.toml").write_text("")
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "python"\n[quality]\nstages = ["check"]\n'
    )
    result = subprocess.run(
        [link, "--repo", tmp_path, action],
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    assert f"+ {ruff} check" in result.stdout
    assert "quality Ruff: check" in result.stdout
    assert "ruff 99.0.0" not in result.stdout


def test_preflight_reports_selected_path_and_never_uses_conflicting_ruff(
    quality_environment,
):
    python, ruff, _, env = quality_environment
    command = [python, "-I", "-m", "forge_ci.verify_tools"]
    subprocess.run(command, env=env, check=True)
    ruff.write_text('#!/bin/sh\necho "ruff 0.0.1"\n')
    result = subprocess.run(
        command, env=env, text=True, capture_output=True, check=False
    )
    assert result.returncode == 1
    assert f"got ruff 0.0.1 ({ruff})" in result.stderr
    assert "forge-ci sync-tools" in result.stderr
    ruff.unlink()
    result = subprocess.run(
        command, env=env, text=True, capture_output=True, check=False
    )
    assert result.returncode == 1
    from forge_ci.environment import is_termux

    expected = ruff.parents[2] / "system" / "ruff" if is_termux() else ruff
    assert f"({expected})" in result.stderr
    assert "99.0.0" not in result.stderr


def test_candidate_correction_uses_the_selected_interpreter(
    tmp_path, quality_environment
):
    python, ruff, _, env = quality_environment
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    result = subprocess.run(
        ["bash", ROOT / "scripts/apply_candidate.sh", tmp_path],
        env={**env, "FORGE_CI_PYTHON": str(python)},
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.count("quality Ruff: check") == 4
    assert result.stdout.count("quality Ruff: format") == 2
    assert "ruff 99.0.0" not in result.stdout
    assert ruff.is_file()


def test_native_probe_prefers_the_quality_environment(tmp_path, quality_environment):
    python, _, _, env = quality_environment
    local = python.with_name("doxygen")
    system = tmp_path / "system/doxygen"
    for executable, version in ((local, "1.15.0"), (system, "1.14.0")):
        executable.write_text(f"#!/bin/sh\necho {version}\n")
        executable.chmod(0o755)
    command = [
        python,
        "-I",
        "-c",
        "from forge_ci.native_tools import probe; print(probe('doxygen').path)",
    ]
    assert subprocess.check_output(command, env=env, text=True).strip() == str(local)
    local.unlink()
    assert subprocess.check_output(command, env=env, text=True).strip() == str(system)
