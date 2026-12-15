"""Exercise private audit report storage."""

import os
import time
from pathlib import Path

import pytest

from forge_audit.authorization import AuditRequest
from forge_audit.private_reports import expire, retain


def test_retention(tmp_path: Path) -> None:
    """Preserve private permissions and remove only expired reports."""
    root = tmp_path / "reports"
    request = AuditRequest(1, 2, "a" * 40, "full")
    correlation = "a" * 36
    retain(root, request, correlation, "{}")
    directory = root / "1" / "2"
    path = directory / f"{correlation}.json"
    assert path.read_text() == "{}"
    assert path.stat().st_mode & 0o777 == 0o600
    assert directory.stat().st_mode & 0o777 == 0o700
    with pytest.raises(FileExistsError):
        retain(root, request, correlation, "{}")
    assert expire(directory, 1) == 0
    old = time.time() - 172800
    os.utime(path, (old, old))
    assert expire(directory, 1) == 1
    assert not path.exists()


def test_unsafe_directory(tmp_path: Path) -> None:
    """Reject a symbolic link as the report root."""
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    root = tmp_path / "reports"
    root.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError):
        retain(root, AuditRequest(1, 2, "a" * 40, "full"), "a" * 36, "{}")


def test_retention_without_hard_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publish atomically when Python does not expose hard links."""
    monkeypatch.delattr(os, "link", raising=False)

    root = tmp_path / "reports"
    request = AuditRequest(1, 2, "a" * 40, "full")
    correlation = "b" * 36

    retain(root, request, correlation, '{"original": true}')

    directory = root / "1" / "2"
    path = directory / f"{correlation}.json"

    assert path.read_text() == '{"original": true}'
    assert path.stat().st_mode & 0o777 == 0o600
    assert directory.stat().st_mode & 0o777 == 0o700

    with pytest.raises(FileExistsError):
        retain(root, request, correlation, '{"replacement": true}')

    assert path.read_text() == '{"original": true}'
    assert list(directory.iterdir()) == [path]
