from __future__ import annotations

import base64
import hashlib

import pytest

from pyleys.media import (
    build_upload_url,
    decrypt_media_bytes,
    download_and_decrypt_media_stream,
    encrypt_media_bytes,
)
from pyleys.media import core as media_core
from pyleys.media.core import encrypt_media_file
from pyleys.messages.wa_message import extract_message_text
from pyleys.proto import WAProto_pb2 as proto


def test_encrypt_decrypt_media_roundtrip_with_mac_validation() -> None:
    data = (b"hello world\n" * 1000) + b"!"
    enc = encrypt_media_bytes(data, media_type="image")

    assert enc.file_length == len(data)
    assert enc.enc_bytes.endswith(enc.mac)
    assert len(enc.mac) == 10

    out = decrypt_media_bytes(
        enc.enc_bytes, media_key=enc.media_key, media_type="image", validate_mac=True
    )
    assert out == data

    # Tamper with the MAC
    tampered = enc.enc_bytes[:-1] + bytes([enc.enc_bytes[-1] ^ 0x01])
    with pytest.raises(ValueError, match=r"MAC mismatch|ciphertext length|padding"):
        decrypt_media_bytes(
            tampered, media_key=enc.media_key, media_type="image", validate_mac=True
        )


def test_file_backed_media_encryption_roundtrips_and_hashes(tmp_path) -> None:
    plaintext = (b"file-backed audio" * 20_000) + b"!"
    source = tmp_path / "source.bin"
    source.write_bytes(plaintext)
    encrypted = encrypt_media_file(source, media_type="audio")
    try:
        enc_bytes = encrypted.enc_path.read_bytes()
        assert encrypted.file_length == len(plaintext)
        assert encrypted.file_sha256 == hashlib.sha256(plaintext).digest()
        assert encrypted.file_enc_sha256 == hashlib.sha256(enc_bytes).digest()
        assert (
            decrypt_media_bytes(enc_bytes, media_key=encrypted.media_key, media_type="audio")
            == plaintext
        )
    finally:
        encrypted.enc_path.unlink(missing_ok=True)


def test_media_type_document_remains_supported() -> None:
    enc_doc = encrypt_media_bytes(b"%PDF-1.7\n...", media_type="document")
    out_doc = decrypt_media_bytes(
        enc_doc.enc_bytes, media_key=enc_doc.media_key, media_type="document", validate_mac=True
    )
    assert out_doc == b"%PDF-1.7\n..."


def test_media_decryption_rejects_missing_mac_by_default() -> None:
    encrypted = encrypt_media_bytes(b"payload", media_type="image")

    with pytest.raises(ValueError, match="MAC is missing"):
        decrypt_media_bytes(
            encrypted.enc_bytes[:-10], media_key=encrypted.media_key, media_type="image"
        )


def test_download_rejects_body_larger_than_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    class Response:
        status = 200

        def getheader(self, _name: str) -> str:
            return "5"

        def read(self, _size: int) -> bytes:
            return b"12345"

        def close(self) -> None:
            pass

    class Connection:
        def close(self) -> None:
            pass

    monkeypatch.setattr(
        media_core, "_open_download_response", lambda *_args, **_kwargs: (Connection(), Response())
    )

    with pytest.raises(ValueError, match="exceeds max_bytes"):
        media_core._download_bytes("https://media.example/file", max_bytes=4)


def test_download_enforces_limit_when_content_length_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Response:
        status = 200

        def __init__(self) -> None:
            self.chunks = iter((b"123", b"456"))

        def getheader(self, _name: str) -> None:
            return None

        def read(self, _size: int) -> bytes:
            return next(self.chunks, b"")

        def close(self) -> None:
            pass

    class Connection:
        def close(self) -> None:
            pass

    monkeypatch.setattr(
        media_core, "_open_download_response", lambda *_args, **_kwargs: (Connection(), Response())
    )

    with pytest.raises(ValueError, match="exceeds max_bytes"):
        media_core._download_bytes("https://media.example/file", max_bytes=4)


def test_download_url_rejects_private_ip() -> None:
    with pytest.raises(ValueError, match="private or reserved"):
        media_core._validate_download_url("http://127.0.0.1/file")


def test_download_connection_uses_the_validated_dns_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolved = ("8.8.8.8", 443)
    monkeypatch.setattr(
        media_core.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", resolved)],
    )
    _, address, port = media_core._validate_download_url("https://changing.example/file")
    connected_to = []
    monkeypatch.setattr(
        media_core.socket,
        "create_connection",
        lambda endpoint, *_args: connected_to.append(endpoint) or object(),
    )
    connection = media_core._PinnedHTTPSConnection("changing.example", port, address, 1.0)

    connection._create_connection(("changing.example", port), 1.0, None)

    assert connected_to == [resolved]


@pytest.mark.asyncio
async def test_media_stream_yields_verified_decrypted_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plaintext = b"streamed media" * 10_000
    encrypted = encrypt_media_bytes(plaintext, media_type="video")

    def fake_download(_url, output, **_kwargs) -> int:
        output.write(encrypted.enc_bytes)
        return len(encrypted.enc_bytes)

    monkeypatch.setattr(media_core, "_download_to_file", fake_download)
    chunks = [
        chunk
        async for chunk in download_and_decrypt_media_stream(
            url="https://media.example/file",
            media_key=encrypted.media_key,
            media_type="video",
        )
    ]
    assert len(chunks) > 1
    assert b"".join(chunks) == plaintext


@pytest.mark.asyncio
async def test_media_stream_does_not_yield_before_mac_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encrypted = encrypt_media_bytes(b"secret", media_type="image")
    tampered = encrypted.enc_bytes[:-1] + bytes([encrypted.enc_bytes[-1] ^ 1])

    def fake_download(_url, output, **_kwargs) -> int:
        output.write(tampered)
        return len(tampered)

    monkeypatch.setattr(media_core, "_download_to_file", fake_download)
    stream = download_and_decrypt_media_stream(
        url="https://media.example/file",
        media_key=encrypted.media_key,
        media_type="image",
    )
    with pytest.raises(ValueError, match="MAC mismatch"):
        await anext(stream)


def test_build_upload_url_matches_baileys_token_encoding() -> None:
    digest = bytes(range(32))
    url = build_upload_url(
        hostname="example.com", auth="a b/+=", media_type="image", file_enc_sha256=digest
    )

    token = base64.b64encode(digest).decode("ascii").replace("+", "-").replace("/", "_").rstrip("=")
    assert url.startswith("https://example.com/mms/image/")
    assert f"/{token}?" in url
    assert "auth=" in url
    assert "token=" in url

    url_doc = build_upload_url(
        hostname="example.com", auth="auth", media_type="document", file_enc_sha256=digest
    )
    assert url_doc.startswith("https://example.com/mms/document/")


def test_extract_message_text_handles_media_captions_and_placeholders() -> None:
    m = proto.Message()
    m.conversation = "hi"
    assert extract_message_text(m) == "hi"

    m = proto.Message()
    m.imageMessage.caption = "cap"
    assert extract_message_text(m) == "cap"

    m = proto.Message()
    m.imageMessage.mimetype = "image/jpeg"
    assert extract_message_text(m) == "[image]"

    m = proto.Message()
    m.audioMessage.ptt = True
    assert extract_message_text(m) == "[voice message]"

    m = proto.Message()
    m.documentMessage.fileName = "file.pdf"
    assert extract_message_text(m) == "[document] file.pdf"

    m = proto.Message()
    m.documentMessage.caption = "here"
    assert extract_message_text(m) == "here"

    m = proto.Message()
    m.contactMessage.displayName = "Alice"
    m.contactMessage.vcard = "BEGIN:VCARD\nFN:Alice\nEND:VCARD\n"
    assert extract_message_text(m) == "[contact] Alice"

    m = proto.Message()
    m.contactsArrayMessage.displayName = "Friends"
    assert extract_message_text(m) == "[contacts] Friends"

    m = proto.Message()
    m.locationMessage.degreesLatitude = 1.2
    m.locationMessage.degreesLongitude = 3.4
    assert extract_message_text(m) == "[location] 1.200000,3.400000"
