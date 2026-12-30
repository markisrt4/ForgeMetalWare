"""Regression coverage for the supported historical qualification transition."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from forge_release import evidence


@pytest.mark.parametrize(
    "failure",
    ["none", "version", "seal", "identity", "policy", "expired", "subprocess"],
)
def test_historical_qualification(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    data = {"tooling": {"version": "0.12.11"}, "policy": "original"}
    monkeypatch.setattr(evidence, "tool_version", lambda: "0.12.12")
    monkeypatch.setattr(evidence, "interpreter", lambda root: Path("/candidate/python"))
    monkeypatch.setattr(evidence, "location", lambda: Path("/evidence"))
    monkeypatch.setattr(evidence, "secret", lambda path: b"test-key")
    seal = evidence.signature(data, b"test-key")
    monkeypatch.setattr(
        evidence, "latest", lambda *args: dict(data, seal="invalid" if failure == "seal" else seal)
    )
    observed = dict(data, policy="different") if failure == "identity" else data
    child = Mock(return_value=json.dumps(observed))
    if failure == "subprocess":
        child.side_effect = subprocess.CalledProcessError(1, "python")
    monkeypatch.setattr(evidence.subprocess, "check_output", child)
    expected = {"tooling": {"version": "0.12.12"}, "policy": "original"}
    monkeypatch.setattr(evidence, "binding", lambda *args: dict(expected))
    verify = Mock()
    if failure in {"policy", "expired"}:
        verify.side_effect = ValueError(failure)
    monkeypatch.setattr(evidence, "verify", verify)
    version = "0.12.10" if failure == "version" else "0.12.11"
    if failure == "none":
        assert evidence.require_historical_local("owner/repo", "a" * 40, version) == data
        verify.assert_called_once_with(data, data)
        assert child.call_args.args[0][:3] == ["/candidate/python", "-I", "-c"]
    else:
        with pytest.raises(ValueError):
            evidence.require_historical_local("owner/repo", "a" * 40, version)
        if failure == "version":
            child.assert_not_called()
        if failure in {"seal", "identity", "subprocess"}:
            verify.assert_not_called()
