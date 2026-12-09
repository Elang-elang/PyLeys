from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, cast

import pytest

from pyleys import DeviceIdentity, Devices
from pyleys.auth.creds import Contact
from pyleys.auth.state import AuthenticationState
from pyleys.auth.utils import init_auth_creds
from pyleys.client.core import _ClientCore
from pyleys.connection.handshake import build_login_payload, build_registration_payload
from pyleys.crypto.hkdf import derive_pairing_code_key
from pyleys.proto import WAProto_pb2 as proto
from pyleys.socket import SocketConfig, WASocket
from pyleys.socket import socket as socket_module
from pyleys.socket.socket import _child, _pairing_rejection_category
from pyleys.utils.bytes import Crockford32
from pyleys.wabinary.types import BinaryNode


class MemoryKeyStore:
    async def get(self, _key_type: str, ids: list[str]) -> dict[str, object]:
        return {key_id: None for key_id in ids}

    async def set(self, _data: Mapping[str, Mapping[str, Any | None]]) -> None:
        return None

    async def clear(self) -> None:
        return None


class OpenTransport:
    is_open = True


def test_crockford_pairing_code_matches_baileys_encoding() -> None:
    assert Crockford32().encode(bytes.fromhex("0001020304")) == "111H51R5"


def test_pairing_code_pbkdf2_key_is_32_bytes() -> None:
    assert len(derive_pairing_code_key("11214155", bytes(32))) == 32


def test_login_payload_accepts_pending_phone_pairing_jid() -> None:
    payload = build_login_payload(
        user_jid="6285794219177@s.whatsapp.net",
        version=(2, 3000, 1043857760),
        browser=("Mac OS", "Chrome"),
        country_code="US",
        sync_full_history=True,
    )

    assert payload.username == 6285794219177
    assert payload.device == 0


def test_registration_payload_uses_centralized_client_metadata() -> None:
    payload = build_registration_payload(
        registration_id=1,
        signed_identity_public=b"identity",
        signed_pre_key_id=1,
        signed_pre_key_public=b"pre-key",
        signed_pre_key_signature=b"signature",
        version=(2, 3000, 1043857760),
        browser=("Mac OS", "Chrome"),
        country_code="US",
        sync_full_history=True,
    )

    assert payload.userAgent.device == "Desktop"
    assert payload.userAgent.osVersion == "0.1"
    props = proto.DeviceProps()
    props.ParseFromString(payload.devicePairingData.deviceProps)
    assert (props.version.primary, props.version.secondary, props.version.tertiary) == (10, 15, 7)


@pytest.mark.asyncio
async def test_request_pairing_code_builds_companion_hello_node() -> None:
    auth = AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    socket = WASocket(config=SocketConfig(), auth=auth)
    cast(Any, socket)._transport = OpenTransport()
    sent: list[BinaryNode] = []

    async def capture(node: BinaryNode, **_kwargs: Any) -> BinaryNode:
        sent.append(node)
        return BinaryNode(tag="iq", attrs={"type": "result", "id": node.attrs["id"]})

    cast(Any, socket).query = capture
    code = await socket.request_pairing_code("+62 857-9421-9177")

    assert len(code) == 8
    assert auth.creds.pairing_code == code
    assert auth.creds.me is not None
    assert auth.creds.me.id == "6285794219177@s.whatsapp.net"
    assert len(sent) == 1
    registration = _child(sent[0], "link_code_companion_reg")
    assert registration is not None
    assert registration.attrs["stage"] == "companion_hello"
    assert _child(registration, "link_code_pairing_wrapped_companion_ephemeral_pub") is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("identity", "expected_platform_id", "expected_display"),
    [
        (Devices.windows.desktop(), "8", "Chrome (Windows)"),
        (Devices.android.app(), "9", "Chrome (Android)"),
    ],
)
async def test_pairing_code_uses_profile_platform_and_browser_display(
    identity: DeviceIdentity, expected_platform_id: str, expected_display: str
) -> None:
    auth = AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    socket = WASocket(config=SocketConfig(browser=identity), auth=auth)
    cast(Any, socket)._transport = OpenTransport()
    sent: list[BinaryNode] = []

    async def capture(node: BinaryNode, **_kwargs: Any) -> BinaryNode:
        sent.append(node)
        return BinaryNode(tag="iq", attrs={"type": "result", "id": node.attrs["id"]})

    cast(Any, socket).query = capture
    await socket.request_pairing_code("6285794219177")

    registration = _child(sent[0], "link_code_companion_reg")
    assert registration is not None
    assert _child(registration, "companion_platform_id").content == expected_platform_id
    assert _child(registration, "companion_platform_display").content == expected_display


@pytest.mark.asyncio
async def test_request_pairing_code_does_not_store_code_on_server_rejection() -> None:
    auth = AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    socket = WASocket(config=SocketConfig(), auth=auth)
    cast(Any, socket)._transport = OpenTransport()

    async def reject(_node: BinaryNode, **_kwargs: Any) -> BinaryNode:
        return BinaryNode(
            tag="iq", attrs={"type": "error", "code": "429", "text": "rate-overlimit"}
        )

    cast(Any, socket).query = reject
    with pytest.raises(socket_module.PairingRequestError) as caught:
        await socket.request_pairing_code("6285794219177")

    assert caught.value.code == 429
    assert caught.value.text == "rate-overlimit"
    assert caught.value.category == "rate_limited"
    assert auth.creds.pairing_code is None
    assert auth.creds.me is None


@pytest.mark.parametrize(
    ("code", "text", "expected"),
    [
        (429, "rate-overlimit", "rate_limited"),
        (452, "feature-not-available", "phone_pairing_unavailable"),
        (400, "bad-request", "ambiguous_bad_request"),
        (405, None, "client_compatibility"),
        (500, "unsupported-platform", "device_profile_rejected"),
        (None, None, "unknown"),
    ],
)
def test_pairing_rejection_classification_is_conservative(
    code: int | None, text: str | None, expected: str
) -> None:
    assert _pairing_rejection_category(code, text) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("registered", "me"),
    [(True, None), (False, object())],
)
async def test_request_pairing_code_returns_none_when_auth_is_not_new(
    registered: bool, me: object | None
) -> None:
    auth = AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    auth.creds.registered = registered
    auth.creds.me = cast(Any, me)
    socket = WASocket(config=SocketConfig(), auth=auth)
    cast(Any, socket)._transport = OpenTransport()

    assert await socket.request_pairing_code("not-a-phone") is None
    assert auth.creds.pairing_code is None


@pytest.mark.asyncio
async def test_client_pairing_safety_option_awaits_guarded_request() -> None:
    class FakeClient:
        def __init__(self) -> None:
            self.auth = type(
                "Auth",
                (),
                {"creds": type("Creds", (), {"registered": True, "me": object()})()},
            )()
            self.socket = type("Socket", (), {"request_pairing_code": self.request_raw})()
            self.safety_called = False

        async def request_raw(self, _phone_number: str) -> str:
            return "unsafe-code"

        async def _safety_request_pairing_code(self, _phone_number: str) -> str | None:
            self.safety_called = True
            return None

    client = FakeClient()
    assert await _ClientCore.request_pairing_code(client, "6285", safety=True) is None
    assert client.safety_called


@pytest.mark.asyncio
async def test_companion_finish_does_not_mark_auth_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth = AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    auth.creds.pairing_code = "111H51R5"
    auth.creds.me = Contact(id="6285@s.whatsapp.net")
    socket = WASocket(config=SocketConfig(), auth=auth)

    class FakeCurve:
        def shared_key(self, _private: bytes, _public: bytes) -> bytes:
            return bytes(32)

    cast(Any, socket)._curve = FakeCurve()
    monkeypatch.setattr(socket_module, "aes_decrypt_ctr", lambda *_args, **_kwargs: bytes(32))
    monkeypatch.setattr(socket_module, "aes_encrypt_gcm", lambda *_args, **_kwargs: bytes(48))

    async def accept_finish(_node: BinaryNode, **_kwargs: object) -> BinaryNode:
        return BinaryNode(tag="iq", attrs={"type": "result"})

    cast(Any, socket).query = accept_finish
    notification = BinaryNode(
        tag="notification",
        attrs={"type": "link_code_companion_reg"},
        content=[
            BinaryNode(
                tag="link_code_companion_reg",
                attrs={},
                content=[
                    BinaryNode(tag="link_code_pairing_ref", attrs={}, content=b"ref"),
                    BinaryNode(tag="primary_identity_pub", attrs={}, content=bytes(32)),
                    BinaryNode(
                        tag="link_code_pairing_wrapped_primary_ephemeral_pub",
                        attrs={},
                        content=bytes(80),
                    ),
                ],
            )
        ],
    )

    await socket._complete_link_code_notification(notification)

    assert auth.creds.registered is False


@pytest.mark.asyncio
async def test_pairing_completion_does_not_block_iq_response_dispatch() -> None:
    auth = AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    auth.creds.pairing_code = "111H51R5"
    socket = WASocket(config=SocketConfig(), auth=auth)
    sent: list[BinaryNode] = []
    finished = asyncio.Event()

    async def capture(node: BinaryNode) -> None:
        sent.append(node)

    async def complete(_notification: BinaryNode) -> None:
        await socket.query(BinaryNode(tag="iq", attrs={"id": "finish-iq", "type": "set"}))
        finished.set()

    cast(Any, socket).send_node = capture
    cast(Any, socket)._complete_link_code_notification = complete
    notification = BinaryNode(tag="notification", attrs={"type": "link_code_companion_reg"})

    await socket._on_link_code_notification(notification)
    await asyncio.sleep(0)
    assert len(sent) == 1

    await socket._dispatch_node(BinaryNode(tag="iq", attrs={"id": "finish-iq", "type": "result"}))
    await asyncio.wait_for(finished.wait(), timeout=1)
