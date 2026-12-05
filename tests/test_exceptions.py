from pyleys.exceptions import (
    AppStateError,
    ConnectionError,
    HandshakeError,
    MediaDownloadError,
    MediaError,
    MessageError,
    ProtocolError,
    PyLeysError,
    SignalError,
    SignalMacError,
    TransportError,
)


def test_exception_hierarchy_groups_existing_errors() -> None:
    assert issubclass(TransportError, ConnectionError)
    assert issubclass(HandshakeError, ConnectionError)
    assert issubclass(ConnectionError, PyLeysError)
    assert issubclass(ProtocolError, PyLeysError)
    assert issubclass(MessageError, PyLeysError)
    assert issubclass(MediaDownloadError, MediaError)
    assert issubclass(MediaError, MessageError)
    assert issubclass(SignalMacError, SignalError)
    assert issubclass(SignalError, PyLeysError)
    assert issubclass(AppStateError, PyLeysError)
