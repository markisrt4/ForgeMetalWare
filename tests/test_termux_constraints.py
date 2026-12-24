"""Keep explicit consumer constraints when Termux uses native packages."""

from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_ci import provision


def test_native_substitution_does_not_discard_consumer_pins() -> None:
    lines = [
        "# native dependencies are independently managed",
        "numpy==2.2.3",
        "ruff==0.17.8",
        "pytest>=9",
        "Pillow >= 10 ; python_version >= '3.11'  # platform package",
        "-c additional-constraints.txt",
        "",
    ]
    assert provision.retained_constraints(lines, []) == lines
    assert provision.retained_constraints(lines, ["numpy"]) == [
        line for line in lines if line != "numpy==2.2.3"
    ]
    assert provision.retained_constraints(lines, ["pillow"]) == [
        line for line in lines if not line.startswith("Pillow ")
    ]


@pytest.mark.parametrize("explicit_drop", [False, True])
@pytest.mark.parametrize("inherited", [False, True])
def test_termux_pip_preserves_constraints(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    explicit_drop: bool,
    inherited: bool,
) -> None:
    constraints = tmp_path / "constraints.txt"
    constraints.write_text(
        "numpy==2.2.3\nruff==0.17.8\npytest>=9\n",
        encoding="utf-8",
    )
    ambient = tmp_path / "additional constraints.txt"
    if inherited:
        ambient.write_text("packaging>=24\n", encoding="utf-8")
        monkeypatch.setenv("PIP_CONSTRAINT", f"'{ambient}'")
    else:
        monkeypatch.delenv("PIP_CONSTRAINT", raising=False)
    observed: list[tuple[list[str], str]] = []

    def fake_run(command: list[str], **kwargs: object) -> Mock:
        if "pip" in command:
            assert "--isolated" in command
            path = Path(command[command.index("-c") + 1])
            observed.append((command, path.read_text(encoding="utf-8")))
        return Mock(returncode=0)

    monkeypatch.setattr(provision.sys, "platform", "android")
    monkeypatch.setattr(provision.sys, "prefix", str(tmp_path / "venv"))
    monkeypatch.setattr(provision.sys, "stdout", StringIO())
    monkeypatch.setattr(provision.subprocess, "run", fake_run)
    command = ["provision", "--install-only", "--constraints", str(constraints), "--native", "numpy"]
    if explicit_drop:
        command.extend(["--drop-constraint", "numpy"])
    command.extend(["--", "-e", ".[quality]"])
    monkeypatch.setattr(provision.sys, "argv", command)

    assert provision.main() == 0
    assert len(observed) == 1
    pip_command, content = observed[0]
    assert "--only-binary=ruff" in pip_command
    files = [
        pip_command[index + 1]
        for index, value in enumerate(pip_command[:-1])
        if value == "-c"
    ]
    assert len(files) == (2 if inherited else 1)
    if inherited:
        assert files[1] == str(ambient)
    assert "ruff==0.17.8\n" in content
    assert "pytest>=9\n" in content
    assert ("numpy==2.2.3\n" in content) is not explicit_drop
    assert constraints.read_text(encoding="utf-8") == (
        "numpy==2.2.3\nruff==0.17.8\npytest>=9\n"
    )
