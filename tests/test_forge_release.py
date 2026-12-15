"""Test release planning and artifact verification without network access."""

import hashlib
from pathlib import Path

import pytest

from forge_ci.release import order, verify_candidate, version_tuple


@pytest.mark.parametrize(
    "version", ["01.0.0", "0.11", "v0.11.0", "0.11.0+dev", "0.11.0/other"]
)
def test_invalid_version(version: str) -> None:
    """Match the stable version grammar of the distribution workflow."""
    with pytest.raises(ValueError):
        version_tuple(version)


def test_order() -> None:
    """Require all prerequisites and reject cycles."""
    assert order(["app", "lib"], {"app": ["lib"]}) == ["forge-ci", "lib", "app"]
    with pytest.raises(ValueError):
        order(["app"], {"app": ["missing"]})
    with pytest.raises(ValueError):
        order(["app", "lib"], {"app": ["lib"], "lib": ["app"]})


def test_integrity(tmp_path: Path) -> None:
    """Bind the revision, wheel and installer to the reviewed manifest."""
    sha = "a" * 40
    (tmp_path / "REVISION").write_text(sha)
    lines = []
    for name in ("bootstrap_quality.sh", "forge_ci-0.11.0-py3-none-any.whl"):
        (tmp_path / name).write_bytes(b"candidate")
        lines.append(hashlib.sha256(b"candidate").hexdigest() + "  " + name)
    (tmp_path / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    assert len(verify_candidate(tmp_path, "0.11.0", sha)) == 64
    (tmp_path / "bootstrap_quality.sh").write_bytes(b"changed")
    with pytest.raises(ValueError):
        verify_candidate(tmp_path, "0.11.0", sha)
