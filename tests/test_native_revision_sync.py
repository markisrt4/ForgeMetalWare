# SPDX-License-Identifier: MIT
"""Regression coverage for verified native dependency synchronization."""

from unittest.mock import Mock

import pytest

from forge_ci import revisions, termux_compat


@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize("version", [">=12", ">=13"])
def test_native_provenance(
    monkeypatch: pytest.MonkeyPatch, verified: bool, version: str
) -> None:
    dist = Mock()
    dist.version = "12.0"
    dist.read_text.return_value = (
        '{"url":"file:///native/pillow","dir_info":{}}'
    )
    monkeypatch.setattr(revisions.metadata, "distribution", lambda name: dist)
    monkeypatch.setattr(revisions.sys, "platform", "android")
    monkeypatch.setattr(termux_compat, "native_tag_mismatch", lambda line: verified)
    dep = revisions.Dependency("pillow", f"pillow{version}", version=version)
    status = revisions.inspect(dep)
    assert status.provenance == ("termux-native" if verified else "local")
    assert status.result == ("matching" if version == ">=12" else "version-mismatch")
    if verified and version == ">=13":
        assert revisions.repair_policy(dep, status) == "manual"


@pytest.mark.parametrize("preserved", [True, False])
def test_native_sync_pin(monkeypatch: pytest.MonkeyPatch, preserved: bool) -> None:
    dep = revisions.Dependency("pillow", "pillow>=12", version=">=12")
    before = revisions.Status(
        "pillow", ">=12", result="matching", version="12.0", provenance="termux-native"
    )
    after = revisions.Status(
        "pillow",
        ">=12",
        result="matching",
        version="12.0",
        provenance="termux-native" if preserved else "unknown",
    )
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(revisions.subprocess, "run", run)
    monkeypatch.setattr(revisions, "inspect", lambda dep: after)
    assert revisions.reconcile_requirements([(dep, before)], dry_run=False) is preserved
    assert run.call_args.args[0][-1] == "pillow==12.0"
