from __future__ import annotations


class PyLeysError(Exception):
    """Base error for the pyleys library."""


class TransportError(PyLeysError):
    """WebSocket transport-level failure."""


class HandshakeError(PyLeysError):
    """Noise/WA handshake failure."""


class DecodeError(PyLeysError):
    """Binary node decoding failure."""


class EncodeError(PyLeysError):
    """Binary node encoding failure."""


class AuthError(PyLeysError):
    """Authentication / credential store failure."""


class SendRejectedError(PyLeysError):
    """
    The server rejected a sent message.

    WhatsApp responds with an `<ack class="message" ... error="...">` stanza.
    """

    def __init__(self, *, code: str, ack_attrs: dict[str, str] | None = None) -> None:
        super().__init__(f"message send rejected (error={code})")
        self.code = code
        self.ack_attrs = ack_attrs or {}


class MediaUploadError(PyLeysError):
    """Media upload to WhatsApp MMG failed."""


class MediaDownloadError(PyLeysError):
    """Media download/decryption failed."""


class MediaRetryError(PyLeysError):
    """WhatsApp could not re-upload the requested media."""

    def __init__(self, message: str, *, status_code: int = 500, data: object | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.data = data
