"""Downstream candidate qualification without hosted operations."""

from graphlib import CycleError
from pathlib import Path

import pytest

from forge_release.registry import release_impact

MATH = "markisrt4/libMathForge"


def registry(tmp_path: Path, *, cycle: bool = False) -> Path:
    path = tmp_path / "repositories.toml"
    path.write_text(
        "schema_version = 1\n"
        + "".join(
            f'[repositories.{key}]\nrelease = {{branch="main", pins="contract"}}\n'
            for key in ("libMathForge", "libEarthForge", "Atlas", "Unrelated")
        )
        + '[release_dependencies]\nlibEarthForge = ["libMathForge"]\nAtlas = ["libEarthForge"]\n'
        + ('libMathForge = ["Atlas"]\n' if cycle else "")
    )
    return path


def test_release_impact(tmp_path: Path) -> None:
    path = registry(tmp_path)
    earth, atlas = release_impact(path, MATH, {"libEarthForge": "ignored"})
    assert earth["direct"] and earth["policy"] == "ignored"
    assert atlas["via"] == ["libEarthForge"] and not atlas["direct"]
    assert atlas["policy"] == "required"
    for invalid in ({"Unrelated": "ignored"}, {"Atlas": "optional"}):
        with pytest.raises(ValueError):
            release_impact(path, MATH, invalid)
    with pytest.raises(CycleError):
        release_impact(registry(tmp_path, cycle=True), MATH, {})


@pytest.mark.parametrize("member", ["other", "../sdk.tar.gz", "sdk.tar.gz"])
def test_closed_candidate_archive(tmp_path: Path, member: str) -> None:
    import io
    import zipfile

    from forge_release.candidate_assets import unpack

    plan = {"artifacts": [{"id": "sdk", "file": "sdk.tar.gz"}]}
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as archive:
        archive.writestr(member, b"candidate")
    if member == "sdk.tar.gz":
        unpack(body.getvalue(), tmp_path, plan)
        assert (tmp_path / member).read_bytes() == b"candidate"
    else:
        with pytest.raises(ValueError, match="inventory"):
            unpack(body.getvalue(), tmp_path, plan)
        assert not list(tmp_path.iterdir())


def test_isolated_earth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from forge_release import consumer_sandbox as sandbox

    path = registry(tmp_path)
    image = "ghcr.io/markisrt4/earth@sha256:" + "e" * 64
    with path.open("a") as out:
        out.write(
            '[repositories.libEarthForge.native_execution]\nruntime="docker"\n'
            f'image="{image}"\n[repositories.libEarthForge.candidate]\n'
            'artifact="sdk"\npackage="MathForge"\n'
        )
    plan = {"artifacts": [{"id": "sdk", "file": "math.tar.gz"}]}
    env = sandbox.environment(path, "libEarthForge", plan)
    earth = release_impact(path, MATH, {})[0]
    earth.update(environment=env, revision="a" * 40)
    run = Mock(return_value=0)
    monkeypatch.setattr(sandbox, "fetch", Mock())
    monkeypatch.setattr(sandbox, "execute_container", run)
    assert sandbox.qualify(earth, tmp_path) == 0
    command = run.call_args.args[0]
    assert image in command and "--network=none" in command and "--pull=never" in command
    assert all(arg.endswith(",readonly") for arg in command if arg.startswith("type=bind"))
    assert "math.tar.gz" in command and "MathForge" in command
