"""Regression coverage for advanced diagnostic reporting."""

import json
import subprocess
from unittest.mock import Mock

from forge_ci import advanced_cli, clipboard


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
        return_value=subprocess.CompletedProcess(
            [], 1, stdout=json.dumps(diagnostics), stderr=""
        )
    )
    transport = Mock(return_value=True)
    monkeypatch.setattr(advanced_cli.subprocess, "run", runner)
    monkeypatch.setattr(clipboard, "copy", transport)
    assert advanced_cli.main(["--repo", str(tmp_path)]) == 1
    payload = transport.call_args.args[0]
    assert isinstance(payload, bytes)
    assert b"RET501" in payload
    assert source.read_text(encoding="utf-8") == original
