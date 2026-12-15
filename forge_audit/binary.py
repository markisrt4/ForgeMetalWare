"""Recognize image metadata containers without decoding image pixels."""

from typing import Literal

from forge_audit.scanner import Finding


def has_gps_directory(data: bytes) -> bool:
    """Recognize a bounded TIFF GPS directory without retaining coordinates."""
    if len(data) < 8 or data[:2] not in (b"II", b"MM"):
        return False
    order: Literal["little", "big"] = "little" if data[:2] == b"II" else "big"
    if int.from_bytes(data[2:4], order) != 42:
        return False
    offset = int.from_bytes(data[4:8], order)
    if offset < 8 or offset + 2 > len(data):
        return False
    count = int.from_bytes(data[offset : offset + 2], order)
    if offset + 2 + count * 12 + 4 > len(data):
        return False
    for start in range(offset + 2, offset + 2 + count * 12, 12):
        entry = data[start : start + 12]
        if int.from_bytes(entry[:2], order) != 0x8825:
            continue
        if int.from_bytes(entry[2:4], order) != 4:
            continue
        if int.from_bytes(entry[4:8], order) != 1:
            continue
        gps = int.from_bytes(entry[8:12], order)
        if gps < 8 or gps + 2 > len(data):
            continue
        size = int.from_bytes(data[gps : gps + 2], order)
        if size and gps + 2 + size * 12 + 4 <= len(data):
            return True
    return False


def inspect_binary(content: bytes) -> list[Finding] | None:
    """Flag metadata-bearing images; return None for unsupported binaries."""
    if content.startswith((b"II*\x00", b"MM\x00*")):
        if len(content) < 8:
            return None
        metadata = [Finding(1, "image_metadata_candidate", "medium")]
        if has_gps_directory(content):
            metadata.append(Finding(1, "image_gps_metadata", "high"))
        return metadata
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        if int.from_bytes(content[4:8], "little") + 8 != len(content):
            return None
        offset = 12
        metadata = []
        while offset < len(content):
            if offset + 8 > len(content):
                return None
            kind = content[offset : offset + 4]
            length = int.from_bytes(content[offset + 4 : offset + 8], "little")
            end = offset + 8 + length
            if end + (length % 2) > len(content):
                return None
            if kind in (b"EXIF", b"XMP "):
                metadata.append(Finding(1, "image_metadata_candidate", "medium"))
                if kind == b"EXIF" and has_gps_directory(
                    content[offset + 8 : end].removeprefix(b"Exif\x00\x00")
                ):
                    metadata.append(Finding(1, "image_gps_metadata", "high"))
            offset = end + (length % 2)
        return metadata
    if content.startswith(b"\xff\xd8"):
        findings: list[Finding] = []
        offset = 2
        while offset + 2 <= len(content):
            if content[offset] != 255:
                return None
            marker = content[offset + 1]
            if marker == 0xD9:
                return findings
            if marker == 0xDA:
                return findings if content.endswith(b"\xff\xd9") else None
            length = int.from_bytes(content[offset + 2 : offset + 4], "big")
            if length < 2 or offset + 2 + length > len(content):
                return None
            if marker in (0xE1, 0xED, 0xFE):
                findings.append(Finding(1, "image_metadata_candidate", "medium"))
                payload = content[offset + 4 : offset + 2 + length]
                if payload.startswith(b"Exif\x00\x00") and has_gps_directory(
                    payload[6:]
                ):
                    findings.append(Finding(1, "image_gps_metadata", "high"))
            offset += 2 + length
        return None
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        offset = 8
        findings = []
        while offset + 12 <= len(content):
            length = int.from_bytes(content[offset : offset + 4], "big")
            kind = content[offset + 4 : offset + 8]
            if offset + 12 + length > len(content):
                return None
            if kind in (b"eXIf", b"tEXt", b"iTXt", b"zTXt"):
                findings.append(Finding(1, "image_metadata_candidate", "medium"))
            if kind == b"eXIf" and has_gps_directory(
                content[offset + 8 : offset + 8 + length]
            ):
                findings.append(Finding(1, "image_gps_metadata", "high"))
            if kind == b"IEND":
                return findings
            offset += 12 + length
        return None
    return None
