"""Encrypted media helpers and lightweight metadata probes."""

from __future__ import annotations

from .core import (
    DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
    EncryptedMedia,
    MediaKeys,
    build_upload_url,
    decrypt_media_bytes,
    download_and_decrypt_media,
    download_and_decrypt_media_stream,
    download_bytes,
    encrypt_media_bytes,
    get_media_keys,
    hkdf_info_key,
    inflate_zlib,
    parse_upload_response,
    url_from_direct_path,
)
from .meta import (
    add_sticker_metadata,
    probe_mp4_duration_s,
    probe_ogg_opus_duration_s,
    probe_webp_size,
)

__all__ = [
    "DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES",
    "EncryptedMedia",
    "MediaKeys",
    "add_sticker_metadata",
    "build_upload_url",
    "decrypt_media_bytes",
    "download_and_decrypt_media",
    "download_and_decrypt_media_stream",
    "download_bytes",
    "encrypt_media_bytes",
    "get_media_keys",
    "hkdf_info_key",
    "inflate_zlib",
    "parse_upload_response",
    "probe_mp4_duration_s",
    "probe_ogg_opus_duration_s",
    "probe_webp_size",
    "url_from_direct_path",
]
