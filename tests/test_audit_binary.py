"""Verify conservative binary metadata detection."""

import struct

import pytest

from forge_audit.binary import has_gps_directory, inspect_binary
from forge_audit.scanner import Finding


def test_jpeg_metadata() -> None:
    """APP1 metadata is flagged without returning its contents."""
    data = b"\xff\xd8\xff\xe1\x00\x06Exif\xff\xd9"
    assert inspect_binary(data) == [Finding(1, "image_metadata_candidate", "medium")]


def test_unknown_binary() -> None:
    """Unsupported formats must not be treated as clean."""
    assert inspect_binary(b"\x00unknown") is None


@pytest.mark.parametrize("order, marker", [("<", b"II"), (">", b"MM")])
def test_gps_metadata(order: str, marker: bytes) -> None:
    """GPS directory references are recognized in either TIFF byte order."""
    tiff = (
        marker
        + struct.pack(order + "HI", 42, 8)
        + struct.pack(order + "HHHIII", 1, 0x8825, 4, 1, 26, 0)
        + struct.pack(order + "HHHIII", 1, 1, 2, 2, 0, 0)
    )
    assert has_gps_directory(tiff)
    assert not has_gps_directory(tiff[:-1])
    payload = b"Exif\x00\x00" + tiff
    jpeg = (
        b"\xff\xd8\xff\xe1"
        + struct.pack(">H", len(payload) + 2)
        + payload
        + b"\xff\xd9"
    )
    assert Finding(1, "image_gps_metadata", "high") in (inspect_binary(jpeg) or [])
    png = (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(tiff))
        + b"eXIf"
        + tiff
        + bytes(4)
        + bytes(4)
        + b"IEND"
        + bytes(4)
    )
    assert Finding(1, "image_gps_metadata", "high") in (inspect_binary(png) or [])
