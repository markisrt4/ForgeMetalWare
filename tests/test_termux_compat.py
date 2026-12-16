"""Check that native tag exceptions cannot mask dependency conflicts."""

import subprocess
from unittest.mock import patch

import pytest

from forge_ci import termux_compat


def test_verified_native_tag(monkeypatch):
    monkeypatch.setattr(termux_compat.sys, "platform", "android")
    result = subprocess.CompletedProcess(
        ["pip", "check"], 1, "pillow 13.0.0 is not supported on this platform\n", ""
    )
    with (
        patch.object(termux_compat.subprocess, "run", return_value=result),
        patch.object(termux_compat, "native_tag_mismatch", return_value=True),
    ):
        termux_compat.check_dependencies(["pip"])


def test_dependency_conflict_still_fails(monkeypatch):
    monkeypatch.setattr(termux_compat.sys, "platform", "android")
    result = subprocess.CompletedProcess(
        ["pip", "check"], 1, "pillow tag mismatch\nmissing dependency\n", ""
    )
    with (
        patch.object(termux_compat.subprocess, "run", return_value=result),
        patch.object(
            termux_compat, "native_tag_mismatch", side_effect=[True, False]
        ),
        pytest.raises(subprocess.CalledProcessError),
    ):
        termux_compat.check_dependencies(["pip"])
