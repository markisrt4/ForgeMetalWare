"""Exercise release artifact verification without network access."""

import hashlib
from pathlib import Path

import pytest

from forge_ci.onboarding_release import verify_checksums


def test_release_checksums(tmp_path: Path) -> None:
    """Accept intact assets and reject corrupted assets."""
    names = ("bootstrap_quality.sh", "forge_ci-0.10.2-py3-none-any.whl")
    digest = hashlib.sha256(b"asset").hexdigest()
    for name in names:
        (tmp_path / name).write_bytes(b"asset")
    (tmp_path / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name in names), encoding="utf-8"
    )
    verify_checksums(tmp_path, "0.10.2")
    (tmp_path / names[0]).write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_checksums(tmp_path, "0.10.2")


def test_offline_requires_regular_pinned_assets(tmp_path: Path) -> None:
    from forge_release.onboarding_release import verify_release

    wheel = tmp_path / "forge_ci-0.12.12-py3-none-any.whl"
    bootstrap = tmp_path / "bootstrap_quality.sh"
    manifest = tmp_path / "SHA256SUMS"
    for asset in (bootstrap, wheel):
        asset.write_bytes(b"example")
    digest = hashlib.sha256(b"example").hexdigest()
    manifest.write_text(f"{digest}  {bootstrap.name}\n{digest}  {wheel.name}\n")
    pin = hashlib.sha256(manifest.read_bytes()).hexdigest()
    for invalid in (None, "b" * 64):
        with pytest.raises(ValueError):
            verify_release("example/tool", "0.12.12", manifest=invalid, offline=tmp_path)
    wheel.unlink()
    wheel.symlink_to(bootstrap)
    with pytest.raises(ValueError, match="Unsafe"):
        verify_release("example/tool", "0.12.12", manifest=pin, offline=tmp_path)


def test_unexpected_checksum_entry(tmp_path: Path) -> None:
    """Reject extra declarations even when the two required hashes match."""
    names = ("bootstrap_quality.sh", "forge_ci-0.12.13-py3-none-any.whl", "unexpected")
    digest = hashlib.sha256(b"asset").hexdigest()
    for name in names:
        (tmp_path / name).write_bytes(b"asset")
    (tmp_path / "SHA256SUMS").write_text("".join(f"{digest}  {name}\n" for name in names))
    with pytest.raises(ValueError, match="inventory"):
        verify_checksums(tmp_path, "0.12.13")


def test_published_manifest(monkeypatch) -> None:
    """Use the provider digest for the manifest, never the wheel or consumer hash."""
    from forge_release import provider
    from forge_release.onboarding_release import published_pin

    assets = [
        {"name": name, "state": "uploaded", "digest": "sha256:" + digest * 64}
        for name, digest in [
            ("forge_ci-1.2.3-py3-none-any.whl", "a"),
            ("bootstrap_quality.sh", "b"),
            ("SHA256SUMS", "c"),
        ]
    ]
    release = dict(
        tag_name="v1.2.3", draft=False, prerelease=False, published_at="now", assets=assets
    )
    monkeypatch.setattr(provider, "request", lambda endpoint: release)
    assert published_pin("owner/dist", None) == ("1.2.3", "c" * 64)
    with pytest.raises(ValueError):
        published_pin("owner/dist", "1.2.4")
    assets[2]["name"] = assets[1]["name"]
    with pytest.raises(ValueError):
        published_pin("owner/dist", None)
