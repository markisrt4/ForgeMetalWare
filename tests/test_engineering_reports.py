"""Smoke fixtures for 0.13 engineering reports and locked upgrades."""

import hashlib
import json
import re
from pathlib import Path

import pytest

from forge_ci import consumer
from forge_ci.analysis_cli import run
from forge_ci.capabilities import QUALITY_ACTIONS, SPECIAL, inventory
from forge_ci.cli_arguments import quality_parser
from forge_ci.cpp_naming import violations
from forge_ci.onboarding_templates import consumer_files


def test_contract_types() -> None:
    source = """namespace io {
    struct Result { int code; };
    enum class State { Ready };
    using Status = Result;
    class Base { protected: bool valid() {return true;} virtual int read() = 0; };
    class ReaderIf { public: virtual Result read() = 0; };
    """
    path = Path("reader_if.hpp")
    assert not violations(path, source + "}")
    findings = violations(
        path, source + "class Disk : public ReaderIf { Result read() override; }; }"
    )
    assert len(findings) == 1 and findings[0][0] == "CPP006"
    assert "io::Disk" in findings[0][1] and ":7" in findings[0][1]


def test_reports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("tree_sitter_cpp")
    for name, other in (("a", "b"), ("b", "a")):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "api.hpp").write_text(
            f'#include "../{other}/api.hpp"\n// comment\nint f(int x) {{\n if(x) return x;\n return 0;\n}}\n'
        )
    (tmp_path / "sample.py").write_text("def g(x):\n    return x if x else 0\n")
    (tmp_path / "CMakeLists.txt").write_text(
        "add_library(a INTERFACE)\ntarget_link_libraries(a INTERFACE b)\ntarget_link_libraries(b PRIVATE a)"
    )
    assert run(tmp_path, "architecture", ["--json", "--forbid", "a->b"]) == 1
    graph = json.loads(capsys.readouterr().out)
    assert graph["targets"]["cycles"] == graph["components"]["cycles"] == [["a", "b"]]
    assert graph["files"]["cycles"] and graph["incomplete"]
    assert run(tmp_path, "size", ["--json", "--max-lines", "1"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["repository"]["functions"] == 3
    assert report["repository"]["comments"] == 2
    assert report["repository"]["maxima"]["complexity"] == 2
    assert report["advisories"]
    assert run(tmp_path, "responsibility", ["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["human_review_required"]


def test_upgrade(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1.0.0"\n')
    files = consumer_files(
        "src", "interfaces", "example/dist", "0.12.1", manifest="a" * 64, quality_extras=[]
    )
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if name.startswith(("scripts/", "ci/")) and name != "ci/forge.lock":
            path.chmod(0o755)
        else:
            path.chmod(0o644)
    lock = tmp_path / "ci/forge.lock"
    before = lock.read_bytes()
    installer = tmp_path / "scripts/install_forge_ci.sh"
    current = installer.read_text()
    legacy = (
        current[: current.index('    if [[ -n "${FORGE_CI_OFFLINE')]
        + current[current.index("    curl -q") :]
    )
    installer.write_text(legacy + "# local customization\n")
    assert consumer.main(tmp_path, ["sync"]) == 1
    assert installer.read_text().endswith("# local customization\n")
    installer.write_text(legacy)
    assert consumer.main(tmp_path, ["sync", "--dry-run"]) == 0
    assert installer.read_text() == legacy
    assert consumer.main(tmp_path, ["sync"]) == 0
    assert installer.read_text() == current
    assets = tmp_path / "assets"
    assets.mkdir()
    manifest = ""
    for name in ("bootstrap_quality.sh", "forge_ci-0.12.12-py3-none-any.whl"):
        (assets / name).write_bytes(b"fixture")
        manifest += hashlib.sha256(b"fixture").hexdigest() + "  " + name + "\n"
    (assets / "SHA256SUMS").write_text(manifest)
    args = [
        "upgrade",
        "--locked",
        "--offline",
        str(assets),
        "--version",
        "0.12.12",
        "--manifest-sha256",
    ]
    assert consumer.main(tmp_path, [*args, "b" * 64]) == 1
    assert lock.read_bytes() == before
    args.append(hashlib.sha256(manifest.encode()).hexdigest())
    assert consumer.main(tmp_path, [*args, "--dry-run"]) == 0
    assert lock.read_bytes() == before
    assert consumer.main(tmp_path, [*args, "--version", "../unsafe"]) == 1
    assert lock.read_bytes() == before
    assert consumer.main(tmp_path, args) == 0
    assert "0.12.12" in lock.read_text()
    assert (lock.parent / "forge.lock.0.12.1.bak").read_bytes() == before
    for action in ("verify", "certify"):
        assert consumer.main(tmp_path, [action, "--offline", str(assets)]) == 0
    (assets / "bootstrap_quality.sh").write_text("tampered")
    assert consumer.main(tmp_path, ["verify", "--offline", str(assets)]) == 1
    with pytest.raises(SystemExit):
        consumer.main(tmp_path, [item for item in args if item != "--locked"])


def test_registry() -> None:
    for language in ("python", "mixed", "cpp", "c"):
        assert set(inventory(language)) == set(QUALITY_ACTIONS) | set(SPECIAL)
    for action in QUALITY_ACTIONS:
        assert quality_parser().parse_args([action]).action == action
    assert inventory("c")["cpp-naming"] == "inapplicable"
    assert inventory("cpp")["types-fix"] == "unimplemented"


def test_workflow_contracts() -> None:
    """Keep checks read-only and scope correction to same-repository drafts."""
    from forge_ci.policy import TOOL_VERSIONS

    workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
    fast = (workflows / "fast-quality.yml").read_text()
    correction = (workflows / "ruff-autocorrect.yml").read_text()
    for workflow in (fast, correction):
        assert "workflow_call:" in workflow
        assert "persist-credentials: false" in workflow
    assert "ruff==" + TOOL_VERSIONS["ruff"] in correction
    validators = fast.split("Check out scoped validators", 1)[1].split("path: validators", 1)[0]
    assert re.search(r"ref: [0-9a-f]{40}$", validators, re.MULTILINE)
    install = next(line for line in fast.splitlines() if "pip install" in line and "ruff==" in line)
    assert "ruff==$(.venv-quality/bin/python -I -B -c" in install
    assert "sys.path.insert(0, sys.argv[1]); from forge_ci.policy import TOOL_VERSIONS" in install
    assert 'print(TOOL_VERSIONS["ruff"])' in install
    assert '"$GITHUB_WORKSPACE/validators"' in install
    assert "contents: read" in fast and "contents: write" not in fast
    assert "github.event.pull_request.draft" in correction
    assert "github.event.pull_request.head.repo.full_name == github.repository" in correction
    assert "--no-unsafe-fixes" in correction and "actions: write" in correction


def test_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only select known test executables from the configured variant."""
    import subprocess

    from forge_ci.native_incremental import selected_tests

    build = tmp_path / "build"
    reply = build / ".cmake/api/v1/reply"
    reply.mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/a.cpp").touch()
    query = build / ".cmake/api/v1/query/codemodel-v2"
    query.parent.mkdir()
    query.touch()
    targets = []
    tests = []
    for name in ("a", "b"):
        (build / name).touch()
        targets.append({"id": name, "jsonFile": name})
        (reply / name).write_text(
            json.dumps(
                {
                    "type": "EXECUTABLE",
                    "id": name,
                    "sources": [{"path": f"tests/{name}.cpp"}],
                    "artifacts": [{"path": name}],
                }
            )
        )
        tests.append(
            {"name": name, "properties": [], "state": "available", "command": [str(build / name)]}
        )
    (reply / "model").write_text(
        json.dumps(
            {
                "paths": {"source": str(tmp_path), "build": str(build)},
                "configurations": [{"name": "Debug", "targets": targets}],
            }
        )
    )
    (reply / "index-a.json").write_text(
        json.dumps({"reply": {"codemodel-v2": {"jsonFile": "model"}}})
    )
    (build / ".forge-toolchain").touch()

    def output(command: list[str], **kwargs: object) -> bytes:
        return b"tests/a.cpp\0" if command[1] == "diff" else b""

    monkeypatch.setattr(subprocess, "check_output", output)
    assert selected_tests(tmp_path, build, tests, "Debug", tmp_path) == ["a"]
    assert selected_tests(tmp_path, build, tests, "Release", tmp_path) == []


def test_governance_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Missing scanners cannot produce a successful result."""
    from forge_ci.governance import run as scan

    monkeypatch.setenv("PATH", "")
    assert (
        scan(tmp_path, ["--gitleaks-config", "missing", "--sbom", str(tmp_path / "bom"), "--json"])
        == 2
    )
    assert json.loads(capsys.readouterr().out)["dependencies"] == 2


def test_special_handlers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise every auxiliary command parser without executing a workflow."""
    from forge_ci.capabilities import dispatch

    monkeypatch.setattr(consumer, "setup", lambda root: 0)
    for action in (*SPECIAL, "size", "architecture"):
        if action == "version":
            monkeypatch.setattr("forge_ci.environment_health.report_version", lambda root: 0)
            assert dispatch(tmp_path, action, []) == 0
        elif action == "consumer-setup":
            assert dispatch(tmp_path, action, []) == 0
        else:
            with pytest.raises(SystemExit) as result:
                dispatch(tmp_path, action, ["--help"])
            assert result.value.code == 0, action
