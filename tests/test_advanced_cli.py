"""Regression coverage for advanced diagnostic reporting."""

import json
import subprocess
from unittest.mock import Mock

from forge_ci import advanced_cli, clipboard
from forge_ci_engine.source_scope import configured_scope


def test_review_copies_bytes_without_editing(monkeypatch, tmp_path):
    source = tmp_path / "example.py"
    original = "def example():\n    return None\n"
    source.write_text(original, encoding="utf-8")
    diagnostics = [
        {
            "code": "RET501",
            "filename": str(source),
            "location": {"row": 2, "column": 5},
        }
    ]
    runner = Mock(
        return_value=subprocess.CompletedProcess([], 1, stdout=json.dumps(diagnostics), stderr="")
    )
    transport = Mock(return_value=True)
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    scope = configured_scope(tmp_path)
    monkeypatch.setattr("forge_ci.advanced_apply.configured_scope", lambda root: scope)
    monkeypatch.setattr(advanced_cli, "scoped_commands", lambda root, plan, executable: plan)
    monkeypatch.setattr(advanced_cli, "ruff_executable", lambda: "ruff")
    monkeypatch.setattr(advanced_cli.subprocess, "run", runner)
    monkeypatch.setattr(clipboard, "copy", transport)
    assert advanced_cli.main(["--repo", str(tmp_path)]) == 1
    payload = transport.call_args.args[0]
    assert isinstance(payload, bytes)
    assert b"RET501" in payload
    assert source.read_text(encoding="utf-8") == original


def test_apply_rechecks_modified_source(monkeypatch, tmp_path):
    source = tmp_path / "example.py"
    source.write_text("def example():\n    return None\n", encoding="utf-8")
    diagnostics = [
        {
            "code": "RET501",
            "filename": str(source),
            "location": {"row": 2, "column": 5},
        }
    ]
    runner = Mock(
        side_effect=[
            subprocess.CompletedProcess([], 1, stdout=json.dumps(diagnostics)),
            subprocess.CompletedProcess([], 0, stdout="[]"),
        ]
    )
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    scope = configured_scope(tmp_path)
    monkeypatch.setattr("forge_ci.advanced_apply.configured_scope", lambda root: scope)
    monkeypatch.setattr(advanced_cli, "scoped_commands", lambda root, plan, executable: plan)
    monkeypatch.setattr(advanced_cli, "ruff_executable", lambda: "ruff")
    monkeypatch.setattr(advanced_cli.subprocess, "run", runner)
    assert advanced_cli.main(["--repo", str(tmp_path), "--fix"]) == 0
    assert runner.call_count == 2
    assert source.read_text(encoding="utf-8") == "def example():\n    return\n"


def test_fix_reports_review_only_findings(monkeypatch, tmp_path, capsys):
    source = tmp_path / "example.py"
    original = "try:\n    raise ValueError()\nexcept ValueError:\n    pass\n"
    source.write_text(original, encoding="utf-8")
    diagnostics = [
        {
            "code": "TRY301",
            "filename": str(source),
            "location": {"row": 2, "column": 5},
        }
    ]
    runner = Mock(
        return_value=subprocess.CompletedProcess([], 1, stdout=json.dumps(diagnostics), stderr="")
    )
    transport = Mock(return_value=True)
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    scope = configured_scope(tmp_path)
    monkeypatch.setattr("forge_ci.advanced_apply.configured_scope", lambda root: scope)
    monkeypatch.setattr(advanced_cli, "scoped_commands", lambda root, plan, executable: plan)
    monkeypatch.setattr(advanced_cli, "ruff_executable", lambda: "ruff")
    monkeypatch.setattr(advanced_cli.subprocess, "run", runner)
    monkeypatch.setattr(clipboard, "copy", transport)
    assert advanced_cli.main(["--repo", str(tmp_path), "--fix"]) == 0
    assert "TRY301 review" in capsys.readouterr().out
    assert b"TRY301 review" in transport.call_args.args[0]
    assert source.read_text(encoding="utf-8") == original
