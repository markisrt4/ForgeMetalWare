"""Guard shared provisioning modes and downstream validation contracts."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / ".github"


def test_provisioning_defaults_to_full_project():
    """Install project dependencies before checking their revisions."""
    action = (ROOT / "actions/provision-quality/action.yml").read_text()
    assert "default: 'true'" in action
    assert action.index("pip install -e") < action.index("Verify dependency revisions")
    assert "steps.project.outputs.extras" in action


def test_tool_only_provisioning_skips_project_verification():
    """Do not require project dependencies in a tool-only environment."""
    action = (ROOT / "actions/provision-quality/action.yml").read_text()
    assert action.count("if: inputs.install-project == 'true'") == 2
    assert "Verify dependency revisions\n      if: inputs.install-project == 'true'" in action


@pytest.mark.parametrize("name", ["build", "types", "unit", "specialized"])
def test_consumer_jobs_use_full_provisioning(name):
    """Every consumer validation job requires project dependencies."""
    workflow = (ROOT / f"workflows/{name}-validation.yml").read_text()
    assert "uses: ./.github/actions/provision-quality" in workflow
    assert "install-project: 'false'" not in workflow


@pytest.mark.parametrize(
    ("manifest", "selected", "omitted"),
    [
        (
            (
                '[project]\nname = "example"\nversion = "0.1.0"\n'
                '[project.optional-dependencies]\ndev = ["pytest"]\n'
                'quality = ["ruff"]\n'
            ),
            "dev,quality",
            False,
        ),
        (
            "[tool.ruff]\nline-length = 100\n",
            "",
            True,
        ),
        (
            (
                '[project]\nname = "example"\nversion = "0.1.0"\n'
                '[project.optional-dependencies]\ndev = ["pytest"]\n'
            ),
            "dev",
            True,
        ),
    ],
)
def test_custom_setup_selects_only_declared_extras(tmp_path, manifest, selected, omitted):
    """Custom requirements-based installers cannot invent PEP 621 extras."""
    import subprocess
    import sys

    action = (ROOT / "actions/provision-quality/action.yml").read_text()
    script = action.split("extras=$(python -I - \"$requested_extras\" <<'PY'\n", 1)[1].split(
        "        PY\n", 1
    )[0]
    script = "\n".join(line[8:] for line in script.splitlines())
    (tmp_path / "pyproject.toml").write_text(manifest)
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script, "dev,quality"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == selected
    assert ("not declared" in proc.stderr) is omitted


def test_custom_setup_selects_extras_after_installation():
    """Preserve full project provisioning and strict checks for declared extras."""
    action = (ROOT / "actions/provision-quality/action.yml").read_text()
    assert action.index('bash "$setup"') < action.index("\n          extras=$(python -I")
    assert "if: inputs.install-project == 'true'" in action
    assert "Verify dependency revisions" in action
