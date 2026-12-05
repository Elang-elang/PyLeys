from __future__ import annotations

import json

import pytest

from pyleys.media import add_sticker_metadata


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        kind + len(payload).to_bytes(4, "little") + payload + (b"\0" if len(payload) & 1 else b"")
    )


def _webp(*chunks: bytes) -> bytes:
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def _exif(data: bytes) -> dict[str, object]:
    offset = 12
    while offset < len(data):
        kind = data[offset : offset + 4]
        size = int.from_bytes(data[offset + 4 : offset + 8], "little")
        payload = data[offset + 8 : offset + 8 + size]
        if kind == b"EXIF":
            return json.loads(payload[22:])
        offset += 8 + size + (size & 1)
    raise AssertionError("EXIF chunk missing")


def test_add_sticker_metadata_preserves_webp_and_writes_whatsapp_fields() -> None:
    source = _webp(_chunk(b"VP8L", b"\x2f\0\0\0\0"))
    result = add_sticker_metadata(
        source,
        {"pack_id": "pack", "name_pack": "PyLeys", "creator": "Tester", "emojis": ["👋"]},
    )

    assert result[:4] == b"RIFF"
    assert int.from_bytes(result[4:8], "little") == len(result) - 8
    assert _exif(result) == {
        "sticker-pack-id": "pack",
        "sticker-pack-name": "PyLeys",
        "sticker-pack-publisher": "Tester",
        "emojis": ["👋"],
    }
    assert b"VP8X" in result


def test_add_sticker_metadata_merges_existing_exif() -> None:
    old = {"sticker-pack-name": "old", "emojis": ["🙂"]}
    header = bytearray.fromhex("49492a00080000000100415707000000000016000000")
    payload = json.dumps(old, separators=(",", ":")).encode()
    header[14:18] = len(payload).to_bytes(4, "little")
    source = _webp(
        _chunk(b"VP8X", b"\0\0\0\0\0\0\0\0\0\0"),
        _chunk(b"VP8L", b"\x2f\0\0\0\0"),
        _chunk(b"EXIF", bytes(header) + payload),
    )

    result = add_sticker_metadata(source, {"name_pack": "new", "creator": "PyLeys"})
    assert _exif(result) == {
        "sticker-pack-name": "new",
        "emojis": ["🙂"],
        "sticker-pack-publisher": "PyLeys",
    }


def test_add_sticker_metadata_validates_input() -> None:
    with pytest.raises(ValueError, match="RIFF WebP"):
        add_sticker_metadata(b"not webp", {"creator": "PyLeys"})
    with pytest.raises(TypeError, match="emojis"):
        add_sticker_metadata(_webp(_chunk(b"VP8L", b"\x2f\0\0\0\0")), {"emojis": "👋"})
