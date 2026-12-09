from __future__ import annotations


class PyLeysError(Exception):
    """Base error for the pyleys library."""


class ConnectionError(PyLeysError):
    """Failure while establishing or maintaining the WhatsApp connection."""


class TransportError(ConnectionError):
    """WebSocket transport-level failure."""


class QueryError(TransportError):
    """A WhatsApp query failed before a valid response arrived."""


class QueryTimeoutError(QueryError, TimeoutError):
    """A WhatsApp query exceeded its response deadline (status 408)."""

    status_code = 408


class QueryConflictError(QueryError):
    """A query id is already being used by another pending query (status 409)."""

    status_code = 409


class PairingRequestError(QueryError):
    """Server rejection of a phone-number pairing-code request."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        text: str | None = None,
        backoff: str | None = None,
        category: str = "unknown",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.text = text
        self.backoff = backoff
        self.category = category


class HandshakeError(ConnectionError):
    """Noise/WA handshake failure."""


class ProtocolError(PyLeysError):
    """Malformed or unsupported protocol data."""


class DecodeError(ProtocolError):
    """Binary node decoding failure."""


class EncodeError(ProtocolError):
    """Binary node encoding failure."""


class AuthError(PyLeysError):
    """Authentication / credential store failure."""


class AuthFileCorruptError(AuthError):
    """An auth JSON file exists but cannot be decoded as valid auth state."""


class SignalError(PyLeysError):
    """Signal protocol failure (E2E)."""


class SignalMacError(SignalError):
    """Signal message MAC verification failure."""


class AppStateError(PyLeysError):
    """App-state synchronization or validation failure."""


class MessageError(PyLeysError):
    """Message construction, submission, or delivery failure."""


class SendRejectedError(MessageError):
    """
    The server rejected a sent message.

    WhatsApp responds with an `<ack class="message" ... error="...">` stanza.
    """

    def __init__(self, *, code: str, ack_attrs: dict[str, str] | None = None) -> None:
        super().__init__(f"message send rejected (error={code})")
        self.code = code
        self.ack_attrs = ack_attrs or {}


class MediaError(MessageError):
    """Media transfer failure."""


class MediaUploadError(MediaError):
    """Media upload to WhatsApp MMG failed."""


class MediaConversionError(MediaError):
    """Media probing, normalization, or waveform generation failed."""


class MediaDownloadError(MediaError):
    """Media download/decryption failed."""


class MediaRetryError(MediaError):
    """WhatsApp could not re-upload the requested media."""

    def __init__(self, message: str, *, status_code: int = 500, data: object | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.data = data
