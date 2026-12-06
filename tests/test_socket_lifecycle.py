from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, cast

import pytest

from pyleys.auth.state import AuthenticationState
from pyleys.auth.utils import init_auth_creds
from pyleys.exceptions import HandshakeError, TransportError
from pyleys.socket import ConnectionUpdate, SocketConfig, WASocket


class MemoryKeyStore:
    async def get(self, _key_type: str, ids: list[str]) -> dict[str, object]:
        return {key_id: None for key_id in ids}

    async def set(self, _data: Mapping[str, Mapping[str, Any | None]]) -> None:
        return None

    async def clear(self) -> None:
        return None


class FailingTransport:
    def __init__(self) -> None:
        self.closed = False

    async def recv(self) -> bytes:
        raise TransportError("websocket recv failed: server closed connection")

    async def close(self) -> None:
        self.closed = True


class IdleTransport:
    def __init__(self) -> None:
        self.closed = False

    async def connect(self) -> None:
        return None

    async def recv(self) -> bytes:
        await asyncio.Future()
        return b""

    async def close(self) -> None:
        self.closed = True


class LeaseKeyStore(MemoryKeyStore):
    def __init__(self) -> None:
        self.released = False

    async def release_exclusive(self) -> None:
        self.released = True


@pytest.mark.asyncio
async def test_receive_failure_releases_transport_and_reports_disconnect_reason() -> None:
    auth = AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    socket = WASocket(config=SocketConfig(auto_reconnect=False), auth=auth)
    transport = FailingTransport()
    cast(Any, socket)._transport = transport
    cast(Any, socket)._noise = object()
    updates: list[ConnectionUpdate] = []
    socket.events.on("connection.update", updates.append)

    await socket._recv_loop()

    assert transport.closed is True
    assert socket._closed is True
    assert len(updates) == 1
    assert updates[0].connection == "close"
    assert str(updates[0].last_disconnect) == "websocket recv failed: server closed connection"


@pytest.mark.asyncio
async def test_unexpected_close_retries_until_connection_succeeds() -> None:
    auth = AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    socket = WASocket(
        config=SocketConfig(
            auto_reconnect=True,
            reconnect_delay_s=0.001,
            reconnect_max_delay_s=0.002,
        ),
        auth=auth,
    )
    attempts = 0

    async def connect() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TransportError("temporary route failure")
        socket._closed = False

    cast(Any, socket).connect = connect

    await socket.close(last_disconnect=TransportError("connection dropped"), reconnect=True)
    for _ in range(50):
        if not socket._closed:
            break
        await asyncio.sleep(0.002)

    assert attempts == 2
    assert socket._closed is False


@pytest.mark.asyncio
async def test_handshake_failure_closes_transport_and_resets_socket() -> None:
    auth = AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    socket = WASocket(config=SocketConfig(version=(2, 3000, 1)), auth=auth)
    transport = IdleTransport()
    cast(Any, socket)._transport = transport

    async def fail_handshake() -> None:
        raise HandshakeError("bad server hello")

    cast(Any, socket)._validate_connection = fail_handshake
    with pytest.raises(HandshakeError, match="bad server hello"):
        await socket.connect()

    assert transport.closed is True
    assert socket._closed is True
    assert socket._recv_task is None
    assert socket._noise is None


@pytest.mark.asyncio
async def test_final_close_releases_auth_lease_when_transport_close_fails() -> None:
    keys = LeaseKeyStore()
    socket = WASocket(
        config=SocketConfig(auto_reconnect=False),
        auth=AuthenticationState(creds=init_auth_creds(), keys=keys),
    )

    async def fail_close() -> None:
        raise OSError("transport close failed")

    cast(Any, socket._transport).close = fail_close
    with pytest.raises(OSError, match="transport close failed"):
        await socket.close()

    assert keys.released
