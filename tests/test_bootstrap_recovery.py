"""Exercise bootstrap recovery with stand-ins for network and package installation."""

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

BOOTSTRAP = Path(__file__).resolve().parents[1] / "scripts/bootstrap_quality.sh"


def _script(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\nset -eu\n" + body)
    path.chmod(0o755)


@pytest.mark.parametrize("state", ["missing", "incomplete", "broken"])
@pytest.mark.parametrize("provision_status", [0, 7, 11, 12])
def test_bootstrap_rebuilds_and_rolls_back_on_provision_failure(
    tmp_path: Path, provision_status: int, state: str
) -> None:
    repo = tmp_path / "project"
    repo.mkdir()
    for name in ("forge-ci.toml", "pyproject.toml"):
        (repo / name).touch()
    old = repo / ".venv-quality"
    if state != "missing":
        old.mkdir()
        (old / "preserved").write_text("old")
    if state == "broken":
        (old / "bin").mkdir()
        (old / "pyvenv.cfg").write_text("old")
        _script(old / "bin/python", "exit 1\n")

    tools = tmp_path / "tools"
    tools.mkdir()
    wheel = "forge_ci-0.10.4-py3-none-any.whl"
    (tools / wheel).write_bytes(b"test wheel")
    digest = hashlib.sha256(b"test wheel").hexdigest()
    (tools / "SHA256SUMS").write_text(f"{digest}  {wheel}\n")
    _script(
        tools / "curl",
        """
while [ "$1" != --output ]; do
    asset=${1##*/}
    shift
done
cp "$FORGE_TEST_TOOLS/$asset" "$2"
""",
    )
    _script(
        tools / "base-python",
        """
if [ "$2" = -c ]; then
    printf '%s\n' "$0"
else
    mkdir -p .venv-quality/bin
    printf 'new' > .venv-quality/pyvenv.cfg
    printf '#!/bin/sh\nexit 0\n' > .venv-quality/bin/python
    chmod +x .venv-quality/bin/python
fi
""",
    )
    host_failure = provision_status in (11, 12)
    _script(tools / "provision", f"exit {7 if provision_status == 7 else 0}\n")
    home = tmp_path / "home"
    runtime = home / ".local/share/forge-ci/runtime"
    runtime.mkdir(parents=True)
    (runtime / "pyvenv.cfg").touch()
    (runtime / "bin").mkdir()
    _script(
        runtime / "bin/python",
        """
case "$*" in
    *"pip install"*) exit 99 ;;
    *"pip check"*) exit "$CHECK_STATUS" ;;
    *"forge_ci.register_commands"*) exit "$REGISTER_STATUS" ;;
esac
exit 0
""",
    )
    key = hashlib.sha256(str(repo.resolve()).encode()).hexdigest()
    baseline = old / f".forge-environment-{key}.sha256"
    if host_failure:
        _script(tools / "provision", f'echo qualified > "{baseline}"\n')

    env = {
        **os.environ,
        "PATH": f"{tools}:{os.environ['PATH']}",
        "QUALITY_PYTHON": str(tools / "base-python"),
        "FORGE_CI_DIST_REPOSITORY": "example/forge-ci-dist",
        "HOME": str(home),
        "FORGE_CI_REGISTER_COMMANDS": "1" if host_failure else "0",
        "CHECK_STATUS": "11" if provision_status == 11 else "0",
        "REGISTER_STATUS": "12" if provision_status == 12 else "0",
        "FORGE_TEST_TOOLS": str(tools),
    }
    result = subprocess.run(
        ["bash", str(BOOTSTRAP), "0.10.4", str(repo), "--", str(tools / "provision")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == provision_status, result.stderr
    if host_failure:
        assert "Repository provisioning: qualified" in result.stdout
        assert "Keeping newer" in result.stdout
        assert "--host-only" in result.stderr
        assert baseline.read_text() == "qualified\n"
        assert not (old / "preserved").exists()
        retry = subprocess.run(
            ["bash", str(BOOTSTRAP), "0.10.4", str(repo), "--host-only"],
            env={**env, "CHECK_STATUS": "0", "REGISTER_STATUS": "0"},
            capture_output=True,
            text=True,
            check=True,
        )
        assert "Host registration: complete" in retry.stdout
        assert baseline.read_text() == "qualified\n"
    elif not provision_status:
        assert "Host registration: disabled" in result.stdout
        assert (old / "pyvenv.cfg").read_text() == "new"
        assert not (old / "preserved").exists()
    elif state == "missing":
        assert not old.exists()
    else:
        assert (old / "preserved").read_text() == "old"
        assert (old / "pyvenv.cfg").exists() == (state == "broken")
    assert not (repo / ".venv-quality.setup.lock").exists()
