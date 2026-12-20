"""Test native linking without requiring Android hardware."""

import pytest

from forge_ci.native_packages import link_packages


def make_package(native, name="numpy", module="numpy"):
    (native / module).mkdir()
    distribution = native / f"{name}-1.0.dist-info"
    distribution.mkdir()
    (distribution / "METADATA").write_text(f"Name: {name}\nVersion: 1.0\n")


def test_links_native_packages_idempotently(tmp_path):
    native = tmp_path / "native"
    site = tmp_path / "site"
    native.mkdir()
    site.mkdir()
    make_package(native)
    make_package(native, "pillow", "PIL")
    link_packages(native, site, ["numpy", "pillow"])
    link_packages(native, site, ["numpy", "pillow"])
    assert (site / "numpy").resolve() == native / "numpy"
    assert (site / "PIL").resolve() == native / "PIL"
    assert (site / "pillow-1.0.dist-info").is_symlink()


def test_conflict_prevents_all_links(tmp_path):
    native = tmp_path / "native"
    site = tmp_path / "site"
    native.mkdir()
    site.mkdir()
    make_package(native)
    make_package(native, "scipy", "scipy")
    (site / "scipy").mkdir()
    with pytest.raises(ValueError, match="Existing package"):
        link_packages(native, site, ["numpy", "scipy"])
    assert not (site / "numpy").exists()


def test_missing_metadata_prevents_all_links(tmp_path):
    native = tmp_path / "native"
    site = tmp_path / "site"
    native.mkdir()
    site.mkdir()
    make_package(native)
    (native / "scipy").mkdir()
    with pytest.raises(ValueError, match="metadata missing"):
        link_packages(native, site, ["numpy", "scipy"])
    assert not (site / "numpy").exists()


def test_unexpected_symlink_is_not_replaced(tmp_path):
    native = tmp_path / "native"
    site = tmp_path / "site"
    native.mkdir()
    site.mkdir()
    make_package(native)
    unexpected = tmp_path / "unexpected"
    unexpected.mkdir()
    (site / "numpy").symlink_to(unexpected, target_is_directory=True)
    with pytest.raises(ValueError, match="Unexpected symlink"):
        link_packages(native, site, ["numpy"])
    assert (site / "numpy").resolve() == unexpected


def test_invalid_native_version_prevents_linking(tmp_path):
    native, site = tmp_path / "native", tmp_path / "site"
    native.mkdir()
    site.mkdir()
    make_package(native)
    (native / "numpy-1.0.dist-info" / "METADATA").write_text("Name: numpy\n")

    with pytest.raises(ValueError, match="Invalid native numpy metadata"):
        link_packages(native, site, ["numpy"])
    assert not list(site.iterdir())
