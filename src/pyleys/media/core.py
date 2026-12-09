from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import os
import secrets
import socket
import tempfile
import urllib.parse
import zlib
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, cast

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ..crypto.aes import _pkcs7_unpad, aes_decrypt_cbc_pkcs7, aes_encrypt_cbc_pkcs7
from ..crypto.hkdf import hkdf_sha256
from ..defaults import DEFAULT_ORIGIN

_DEF_HOST = "mmg.whatsapp.net"
DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES = 256 * 1024 * 1024
_DOWNLOAD_CHUNK_SIZE = 64 * 1024

# Mirrors Baileys Defaults (MIT) closely.
_MEDIA_PATH_MAP: dict[str, str] = {
    "image": "/mms/image",
    "video": "/mms/video",
    "gif": "/mms/video",
    "document": "/mms/document",
    "audio": "/mms/audio",
    "ptt": "/mms/audio",
    "sticker": "/mms/image",
    "thumbnail-link": "/mms/image",
    # History/app-state use the same MMG host but different paths.
    "md-msg-hist": "/mms/md-app-state",
    "md-app-state": "",
}
_NEWSLETTER_MEDIA_PATH_MAP = {
    "audio": "/newsletter/newsletter-audio",
    "gif": "/newsletter/newsletter-gif",
    "image": "/newsletter/newsletter-image",
    "ptt": "/newsletter/newsletter-ptt",
    "ptv": "/newsletter/newsletter-ptv",
    "sticker": "/newsletter/newsletter-sticker",
    "video": "/newsletter/newsletter-video",
}

_MEDIA_HKDF_KEY_MAPPING: dict[str, str] = {
    "audio": "Audio",
    "ptt": "Audio",
    "document": "Document",
    "gif": "Video",
    "image": "Image",
    "sticker": "Image",
    "video": "Video",
    "thumbnail-document": "Document Thumbnail",
    "thumbnail-image": "Image Thumbnail",
    "thumbnail-video": "Video Thumbnail",
    "thumbnail-link": "Link Thumbnail",
    "md-msg-hist": "History",
    "md-app-state": "App State",
}


def hkdf_info_key(media_type: str) -> bytes:
    """
    HKDF info label for WhatsApp media.

    `media_type` matches Baileys' `MediaType` values (e.g. `image`, `audio`, `ptt`).
    """

    label = _MEDIA_HKDF_KEY_MAPPING.get(media_type)
    if not label:
        raise ValueError(f"unsupported media_type: {media_type!r}")
    return f"WhatsApp {label} Keys".encode()


@dataclass(frozen=True, slots=True)
class MediaKeys:
    iv: bytes
    cipher_key: bytes
    mac_key: bytes


def get_media_keys(media_key: bytes, media_type: str) -> MediaKeys:
    """
    Derive (iv, cipher_key, mac_key) from a 32-byte `mediaKey`.

    Mirrors Baileys' `getMediaKeys` which expands to 112 bytes and slices:
    - iv: 16
    - cipherKey: 32
    - macKey: 32
    """

    if not media_key:
        raise ValueError("media_key is empty")
    expanded = hkdf_sha256(ikm=media_key, length=112, salt=b"", info=hkdf_info_key(media_type))
    return MediaKeys(iv=expanded[:16], cipher_key=expanded[16:48], mac_key=expanded[48:80])


@dataclass(frozen=True, slots=True)
class EncryptedMedia:
    """
    Result of WhatsApp media encryption.

    `enc_bytes` is the uploaded/downloaded payload: AES-CBC ciphertext + 10-byte MAC.
    """

    media_key: bytes
    enc_bytes: bytes
    file_sha256: bytes
    file_enc_sha256: bytes
    file_length: int
    mac: bytes


@dataclass(frozen=True, slots=True)
class EncryptedMediaFile:
    """File-backed encrypted media; the caller owns and removes ``enc_path``."""

    media_key: bytes
    enc_path: Path
    file_sha256: bytes
    file_enc_sha256: bytes
    file_length: int
    mac: bytes

    @property
    def enc_length(self) -> int:
        return self.enc_path.stat().st_size


def _b64_for_upload(raw: bytes) -> str:
    """
    WhatsApp media upload token encoding (matches Baileys).

    - base64
    - replace '+' -> '-', '/' -> '_'
    - strip '=' padding
    """

    b64 = base64.b64encode(raw).decode("ascii")
    return b64.replace("+", "-").replace("/", "_").rstrip("=")


def build_upload_url(
    *,
    hostname: str,
    auth: str,
    media_type: str,
    file_enc_sha256: bytes,
    newsletter: bool = False,
) -> str:
    path = (
        _NEWSLETTER_MEDIA_PATH_MAP.get(media_type, _MEDIA_PATH_MAP.get(media_type))
        if newsletter
        else _MEDIA_PATH_MAP.get(media_type)
    )
    if path is None:
        raise ValueError(f"unsupported media_type for upload: {media_type!r}")

    token = _b64_for_upload(file_enc_sha256)
    # Baileys applies encodeURIComponent after base64-url conversion. The token is already URL-safe,
    # but quoting keeps us aligned and future-proof.
    token_q = urllib.parse.quote(token, safe="")
    auth_q = urllib.parse.quote(auth, safe="")
    return f"https://{hostname}{path}/{token_q}?auth={auth_q}&token={token_q}"


def encrypt_media_bytes(data: bytes, *, media_type: str) -> EncryptedMedia:
    """
    Encrypt raw media bytes for WhatsApp upload.

    Algorithm (matches Baileys):
    - mediaKey: 32 random bytes
    - derive iv/cipherKey/macKey via HKDF(mediaKey, info=hkdfInfoKey(type), len=112)
    - ciphertext := AES-256-CBC(PKCS7(data))
    - mac := HMAC-SHA256(macKey, iv || ciphertext)[:10]
    - enc_bytes := ciphertext || mac
    - fileSha256 := SHA256(data)
    - fileEncSha256 := SHA256(enc_bytes)
    """

    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes-like")
    plaintext = bytes(data)
    media_key = secrets.token_bytes(32)

    keys = get_media_keys(media_key, media_type)
    ciphertext = aes_encrypt_cbc_pkcs7(plaintext, key=keys.cipher_key, iv=keys.iv)
    mac_full = hmac.new(keys.mac_key, keys.iv + ciphertext, hashlib.sha256).digest()
    mac = mac_full[:10]
    enc_bytes = ciphertext + mac

    file_sha256 = hashlib.sha256(plaintext).digest()
    file_enc_sha256 = hashlib.sha256(enc_bytes).digest()
    return EncryptedMedia(
        media_key=media_key,
        enc_bytes=enc_bytes,
        file_sha256=file_sha256,
        file_enc_sha256=file_enc_sha256,
        file_length=len(plaintext),
        mac=mac,
    )


def encrypt_media_file(path: str | Path, *, media_type: str) -> EncryptedMediaFile:
    """Encrypt a media file in bounded chunks into a private temporary file."""
    source = Path(path)
    media_key = secrets.token_bytes(32)
    keys = get_media_keys(media_key, media_type)
    encryptor = Cipher(algorithms.AES(keys.cipher_key), modes.CBC(keys.iv)).encryptor()
    padder = padding.PKCS7(algorithms.AES.block_size).padder()
    media_mac = hmac.new(keys.mac_key, keys.iv, hashlib.sha256)
    plain_hash = hashlib.sha256()
    encrypted_hash = hashlib.sha256()
    fd, temp_name = tempfile.mkstemp(prefix="pyleys-media-", suffix=".enc")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as output_file, source.open("rb") as input_file:
            while chunk := input_file.read(_DOWNLOAD_CHUNK_SIZE):
                plain_hash.update(chunk)
                encrypted = encryptor.update(padder.update(chunk))
                if encrypted:
                    output_file.write(encrypted)
                    media_mac.update(encrypted)
                    encrypted_hash.update(encrypted)
            tail = encryptor.update(padder.finalize()) + encryptor.finalize()
            if tail:
                output_file.write(tail)
                media_mac.update(tail)
                encrypted_hash.update(tail)
            mac = media_mac.digest()[:10]
            output_file.write(mac)
            encrypted_hash.update(mac)
        return EncryptedMediaFile(
            media_key=media_key,
            enc_path=temp_path,
            file_sha256=plain_hash.digest(),
            file_enc_sha256=encrypted_hash.digest(),
            file_length=source.stat().st_size,
            mac=mac,
        )
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def decrypt_media_bytes(
    enc_bytes: bytes,
    *,
    media_key: bytes,
    media_type: str,
    validate_mac: bool = True,
) -> bytes:
    """
    Decrypt WhatsApp media bytes downloaded from MMG.

    The on-wire payload is AES-CBC ciphertext with a trailing 10-byte MAC. MAC
    verification is enabled by default; set ``validate_mac=False`` only for a
    known legacy payload that does not carry the MAC.
    """

    if not isinstance(enc_bytes, (bytes, bytearray, memoryview)):
        raise TypeError("enc_bytes must be bytes-like")
    raw = bytes(enc_bytes)
    keys = get_media_keys(media_key, media_type)

    mac: bytes | None = None
    ciphertext = raw

    # MAC is 10 bytes; AES-CBC ciphertext must be a multiple of 16 bytes.
    has_mac = len(raw) >= 26 and ((len(raw) - 10) % 16) == 0
    if has_mac:
        ciphertext = raw[:-10]
        mac = raw[-10:]

    if validate_mac and mac is None:
        raise ValueError("media MAC is missing or truncated")

    if validate_mac:
        assert mac is not None
        exp = hmac.new(keys.mac_key, keys.iv + ciphertext, hashlib.sha256).digest()[:10]
        if not hmac.compare_digest(exp, mac):
            raise ValueError("media MAC mismatch")

    if len(ciphertext) % 16 != 0:
        raise ValueError("invalid media ciphertext length")

    return aes_decrypt_cbc_pkcs7(ciphertext, key=keys.cipher_key, iv=keys.iv)


def url_from_direct_path(direct_path: str) -> str:
    if not direct_path.startswith("/"):
        direct_path = "/" + direct_path
    return f"https://{_DEF_HOST}{direct_path}"


def _validate_download_url(url: str) -> tuple[urllib.parse.SplitResult, tuple[object, ...], int]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("media URL must use HTTP(S) and include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("media URL must not include credentials")
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    if not 1 <= port <= 65535:
        raise ValueError("media URL port must be between 1 and 65535")

    hostname = parsed.hostname.rstrip(".").lower()
    if hostname == "localhost" or hostname.endswith(".localhost") or hostname.endswith(".local"):
        raise ValueError("media URL cannot target a local hostname")

    try:
        resolved = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"media hostname could not be resolved: {hostname}") from exc
    if not resolved or any(not ipaddress.ip_address(item[4][0]).is_global for item in resolved):
        raise ValueError("media URL cannot target a private or reserved address")
    return parsed, cast(tuple[object, ...], resolved[0][4]), port


class _PinnedAddressMixin:
    _resolved_address: tuple[object, ...]

    def _connect_pinned(
        self,
        _address: tuple[object, ...],
        timeout: float | None,
        source_address: tuple[str, int] | None,
    ) -> socket.socket:
        return socket.create_connection(
            cast(tuple[str | None, bytes | str | int | None], self._resolved_address),
            timeout,
            source_address,
        )


class _PinnedHTTPConnection(_PinnedAddressMixin, http.client.HTTPConnection):
    def __init__(self, host: str, port: int, address: tuple[object, ...], timeout: float) -> None:
        self._resolved_address = address
        super().__init__(host, port, timeout=timeout)
        self._create_connection = self._connect_pinned


class _PinnedHTTPSConnection(_PinnedAddressMixin, http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, address: tuple[object, ...], timeout: float) -> None:
        self._resolved_address = address
        super().__init__(host, port, timeout=timeout)
        self._create_connection = self._connect_pinned


_REDIRECT_STATUS = {301, 302, 303, 307, 308}


def _open_download_response(
    url: str, *, origin: str, timeout_s: float
) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
    for _ in range(6):
        parsed, address, port = _validate_download_url(url)
        host = parsed.hostname or ""
        connection_type = (
            _PinnedHTTPSConnection if parsed.scheme == "https" else _PinnedHTTPConnection
        )
        connection = connection_type(host, port, address, timeout_s)
        target = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
        try:
            connection.request(
                "GET",
                target,
                headers={"Origin": origin, "User-Agent": "pyleys/0.1"},
            )
            response = connection.getresponse()
        except (OSError, http.client.HTTPException):
            connection.close()
            raise
        if response.status not in _REDIRECT_STATUS or not response.getheader("Location"):
            return connection, response
        url = urllib.parse.urljoin(url, response.getheader("Location") or "")
        connection.close()
    raise ValueError("media URL exceeded the redirect limit")


def _download_to_file(
    url: str,
    output: IO[bytes],
    *,
    origin: str = DEFAULT_ORIGIN,
    max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
    timeout_s: float = 30.0,
) -> int:
    if max_bytes is not None and max_bytes <= 0:
        raise ValueError("max_bytes must be positive or None")
    connection, response = _open_download_response(url, origin=origin, timeout_s=timeout_s)
    try:
        content_length = response.getheader("Content-Length")
        if content_length is not None and max_bytes is not None:
            try:
                response_size = int(content_length)
            except ValueError as exc:
                raise ValueError("media response has invalid Content-Length") from exc
            if response_size > max_bytes:
                raise ValueError("media response exceeds max_bytes")

        total = 0
        while chunk := response.read(_DOWNLOAD_CHUNK_SIZE):
            total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise ValueError("media response exceeds max_bytes")
            output.write(chunk)
        if response.status < 200 or response.status >= 300:
            raise http.client.HTTPException(f"media server returned HTTP {response.status}")
        return total
    finally:
        response.close()
        connection.close()


def _download_bytes(
    url: str,
    *,
    origin: str = DEFAULT_ORIGIN,
    max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
    timeout_s: float = 30.0,
) -> bytes:
    output = io.BytesIO()
    _download_to_file(url, output, origin=origin, max_bytes=max_bytes, timeout_s=timeout_s)
    return output.getvalue()


async def download_bytes(
    url: str,
    *,
    origin: str = DEFAULT_ORIGIN,
    max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
    timeout_s: float = 30.0,
) -> bytes:
    """Download HTTP(S) media with a size limit and local-address protection."""
    return await asyncio.to_thread(
        _download_bytes,
        url,
        origin=origin,
        max_bytes=max_bytes,
        timeout_s=timeout_s,
    )


async def download_to_temp_file(
    url: str,
    *,
    origin: str = DEFAULT_ORIGIN,
    max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
    timeout_s: float = 30.0,
) -> Path:
    """Stream HTTP(S) media into a private temporary file and return its path."""

    def download() -> Path:
        fd, name = tempfile.mkstemp(prefix="pyleys-input-", suffix=".media")
        os.close(fd)
        path = Path(name)
        try:
            with path.open("wb") as output:
                _download_to_file(
                    url,
                    output,
                    origin=origin,
                    max_bytes=max_bytes,
                    timeout_s=timeout_s,
                )
            return path
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    return await asyncio.to_thread(download)


def _decrypt_spooled_media(
    source: IO[bytes],
    *,
    media_key: bytes,
    media_type: str,
    validate_mac: bool,
) -> Iterator[bytes]:
    keys = get_media_keys(media_key, media_type)
    source.seek(0, 2)
    total_size = source.tell()
    has_mac = total_size >= 26 and (total_size - 10) % 16 == 0
    if validate_mac and not has_mac:
        raise ValueError("media MAC is missing or truncated")
    ciphertext_size = total_size - 10 if has_mac else total_size
    if ciphertext_size == 0 or ciphertext_size % 16:
        raise ValueError("invalid media ciphertext length")

    if has_mac and validate_mac:
        mac = hmac.new(keys.mac_key, keys.iv, hashlib.sha256)
        source.seek(0)
        remaining = ciphertext_size
        while remaining:
            chunk = source.read(min(_DOWNLOAD_CHUNK_SIZE, remaining))
            if not chunk:
                raise ValueError("media ciphertext is truncated")
            mac.update(chunk)
            remaining -= len(chunk)
        received_mac = source.read(10)
        if not hmac.compare_digest(mac.digest()[:10], received_mac):
            raise ValueError("media MAC mismatch")

    source.seek(0)
    decryptor = Cipher(algorithms.AES(keys.cipher_key), modes.CBC(keys.iv)).decryptor()
    remaining = ciphertext_size
    pending = b""
    while remaining:
        chunk = source.read(min(_DOWNLOAD_CHUNK_SIZE, remaining))
        if not chunk:
            raise ValueError("media ciphertext is truncated")
        remaining -= len(chunk)
        pending += decryptor.update(chunk)
        if len(pending) > 16:
            yield pending[:-16]
            pending = pending[-16:]
    tail = _pkcs7_unpad(pending + decryptor.finalize())
    if tail:
        yield tail


def _next_media_chunk(iterator: Iterator[bytes]) -> bytes | None:
    try:
        return next(iterator)
    except StopIteration:
        return None


async def download_and_decrypt_media_stream(
    *,
    direct_path: str | None = None,
    url: str | None = None,
    media_key: bytes,
    media_type: str,
    origin: str = DEFAULT_ORIGIN,
    validate_mac: bool = True,
    max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
    timeout_s: float = 30.0,
) -> AsyncIterator[bytes]:
    """Download to a spooled file, verify its MAC, then yield decrypted chunks."""
    if url is None:
        if not direct_path:
            raise ValueError("either url or direct_path is required")
        url = url_from_direct_path(direct_path)

    with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b") as source:
        await asyncio.to_thread(
            _download_to_file,
            url,
            source,
            origin=origin,
            max_bytes=max_bytes,
            timeout_s=timeout_s,
        )
        chunks = _decrypt_spooled_media(
            source,
            media_key=media_key,
            media_type=media_type,
            validate_mac=validate_mac,
        )
        while chunk := await asyncio.to_thread(_next_media_chunk, chunks):
            yield chunk


async def download_and_decrypt_media(
    *,
    direct_path: str | None = None,
    url: str | None = None,
    media_key: bytes,
    media_type: str,
    origin: str = DEFAULT_ORIGIN,
    validate_mac: bool = True,
    max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
    timeout_s: float = 30.0,
) -> bytes:
    """
    Download and AES-CBC decrypt a WhatsApp media payload.

    This verifies and strips the trailing 10-byte MAC by default. ``max_bytes``
    bounds the encrypted response size; pass ``None`` only for trusted large media.
    """

    plaintext = bytearray()
    async for chunk in download_and_decrypt_media_stream(
        direct_path=direct_path,
        url=url,
        media_key=media_key,
        media_type=media_type,
        origin=origin,
        validate_mac=validate_mac,
        max_bytes=max_bytes,
        timeout_s=timeout_s,
    ):
        plaintext.extend(chunk)
    return bytes(plaintext)


def inflate_zlib(data: bytes) -> bytes:
    return zlib.decompress(data)


def parse_upload_response(body: bytes) -> dict[str, object]:
    """
    Parse JSON returned by WhatsApp media upload endpoint.
    """

    try:
        parsed = json.loads(body.decode("utf-8"))
    except Exception as e:
        raise ValueError(f"invalid upload response json: {e}") from e
    if not isinstance(parsed, dict):
        raise ValueError("invalid upload response type")
    return parsed
