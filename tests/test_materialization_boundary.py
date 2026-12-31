"""Regression coverage for Android materialization trust boundaries."""

import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from forge_release import materialization as material

APP = Path("/data/data/com.termux")
FILES = APP / "files"
PREFIX = FILES / "usr"
DESTINATION = PREFIX / "tmp"
UID = 10336


@pytest.fixture
def layout(monkeypatch):
    """Provide the observed application-private Android layout."""
    entries = {
        APP: (UID, UID, 0o700),
        FILES: (UID, UID, 0o771),
        PREFIX: (UID, UID, 0o700),
        Path("/data"): (1000, 1000, 0o771),
        Path("/data/data"): (1000, 1000, 0o771),
    }

    def lstat(path):
        owner, group, mode = entries[path]
        return SimpleNamespace(
            st_uid=owner,
            st_gid=group,
            st_mode=stat.S_IFDIR | mode,
        )

    monkeypatch.setattr(material.sys, "platform", "android")
    monkeypatch.setattr(material.sys, "base_prefix", str(PREFIX))
    monkeypatch.setattr(material.os, "geteuid", lambda: UID)
    monkeypatch.setattr(material.os, "access", lambda *args: False)
    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(Path, "resolve", lambda self, **kwargs: self)
    return entries


def test_qualified_boundary(layout):
    """Accept only the expected application hierarchy."""
    assert material.termux_boundary(DESTINATION) == frozenset(
        (FILES, Path("/data"), Path("/data/data"))
    )


@pytest.mark.parametrize(
    ("path", "identity"),
    [
        (APP, (UID, UID, 0o770)),
        (APP, (1000, 1000, 0o700)),
        (FILES, (UID, 9997, 0o771)),
        (FILES, (UID, UID, 0o777)),
        (PREFIX, (UID, UID, 0o770)),
        (Path("/data"), (UID, UID, 0o771)),
        (Path("/data/data"), (1000, 1000, 0o777)),
    ],
)
def test_reject_unsafe_layout(layout, path, identity):
    """Reject unexpected ownership and permissions."""
    layout[path] = identity
    assert not material.termux_boundary(DESTINATION)


def test_reject_writable_system_ancestor(layout, monkeypatch):
    """Reject writable system ancestors."""
    monkeypatch.setattr(material.os, "access", lambda *args: True)
    assert not material.termux_boundary(DESTINATION)


def test_reject_external_destination(layout):
    """Never extend the exception outside the application."""
    assert not material.termux_boundary(Path("/storage/emulated/0"))


def test_reject_non_android(layout, monkeypatch):
    """Preserve conventional platform trust policy."""
    monkeypatch.setattr(material.sys, "platform", "linux")
    assert not material.termux_boundary(DESTINATION)


def test_reject_unrelated_runtime(layout, monkeypatch):
    """Require the expected application runtime."""
    monkeypatch.setattr(material.sys, "base_prefix", "/usr")
    assert not material.termux_boundary(DESTINATION)


def test_reject_aliased_boundary(layout, monkeypatch):
    """Reject redirected application directories."""
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda self, **kwargs: Path("/redirected"),
    )
    assert not material.termux_boundary(DESTINATION)
