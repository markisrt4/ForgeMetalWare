"""Regression coverage for checksum-pinned wheel provenance."""

import pytest

from forge_ci.revisions import Status, compare_source, parse_requirement

URL = "https://example.org/releases/example-1.0-py3-none-any.whl"
DIGEST = "a" * 64


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        ({"hashes": {"sha256": DIGEST}}, "matching"),
        ({"hash": "sha256=" + DIGEST}, "matching"),
        ({"hashes": {"sha256": "b" * 64}}, "revision-mismatch"),
        ({}, "unverifiable"),
        ({"hashes": {"sha256": DIGEST}, "hash": "sha256=" + "b" * 64}, "unverifiable"),
    ],
)
def test_archive_provenance(info: dict[str, object], expected: str) -> None:
    dep = parse_requirement(f"example @ {URL}#sha256={DIGEST}", optional=False, extras=())
    assert dep is not None
    status = Status("example", DIGEST)
    assert compare_source(status, dep, {"url": URL, "archive_info": info}) == expected


@pytest.mark.parametrize("suffix", ["", "#sha256=abc", "#md5=" + "a" * 32])
def test_unpinned_wheel_rejected(suffix: str) -> None:
    with pytest.raises(ValueError, match="SHA-256"):
        parse_requirement(f"example @ {URL}{suffix}", optional=False, extras=())
