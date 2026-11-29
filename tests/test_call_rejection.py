from __future__ import annotations

import pytest

from pyleys.auth.creds import Contact
from pyleys.auth.state import AuthenticationState
from pyleys.auth.utils import init_auth_creds
from pyleys.socket import WASocket
from pyleys.wabinary.types import BinaryNode


class EmptyKeyStore:
    async def get(self, _key_type: str, ids: list[str]) -> dict[str, object]:
        return {key_id: None for key_id in ids}

    async def set(self, _data: dict[str, dict[str, object | None]]) -> None:
        return None

    async def clear(self) -> None:
        return None


def make_socket() -> WASocket:
    creds = init_auth_creds()
    creds.me = Contact(id="6285000000000:1@s.whatsapp.net", lid="123456789@lid")
    socket = object.__new__(WASocket)
    socket.auth = AuthenticationState(creds=creds, keys=EmptyKeyStore())
    return socket


def incoming_offer(*, caller: str = "6285111111111@s.whatsapp.net") -> BinaryNode:
    return BinaryNode(
        tag="call",
        attrs={"id": "offer-stanza-id", "from": caller},
        content=[
            BinaryNode(
                tag="offer",
                attrs={"call-id": "logical-call-id", "call-creator": "caller@lid"},
            )
        ],
    )


@pytest.mark.asyncio
async def test_incoming_call_is_acked_and_offer_receipt_preserves_identifiers() -> None:
    socket = make_socket()
    sent: list[BinaryNode] = []

    async def send_node(node: BinaryNode) -> None:
        sent.append(node)

    socket.send_node = send_node
    await socket._ack_call_stanza(incoming_offer())

    ack, receipt = sent
    assert ack.tag == "ack"
    assert ack.attrs == {
        "id": "offer-stanza-id",
        "to": "6285111111111@s.whatsapp.net",
        "class": "call",
    }
    assert receipt.tag == "receipt"
    assert receipt.attrs == {
        "id": "offer-stanza-id",
        "to": "6285111111111@s.whatsapp.net",
        "from": "6285000000000:1@s.whatsapp.net",
    }
    assert receipt.content[0].tag == "offer"
    assert receipt.content[0].attrs == {
        "call-id": "logical-call-id",
        "call-creator": "caller@lid",
    }


@pytest.mark.asyncio
async def test_reject_call_node_uses_offer_creator_and_valid_wire_shape() -> None:
    socket = make_socket()
    sent: list[BinaryNode] = []

    async def query(node: BinaryNode, *, timeout_s: float = 60.0) -> BinaryNode:
        node.attrs.setdefault("id", "reject-stanza-id")
        sent.append(node)
        return BinaryNode(tag="ack", attrs={"id": node.attrs["id"]})

    socket.query = query
    await socket.reject_call(incoming_offer(caller="caller@lid"), timeout_s=3.0)

    stanza = sent[0]
    assert stanza.tag == "call"
    assert stanza.attrs == {"to": "caller@lid", "id": "reject-stanza-id"}
    assert len(stanza.content) == 1
    assert stanza.content[0].tag == "reject"
    assert stanza.content[0].attrs == {
        "call-id": "logical-call-id",
        "call-creator": "caller@lid",
    }


@pytest.mark.asyncio
async def test_reject_call_rejects_non_offer_nodes() -> None:
    socket = make_socket()
    with pytest.raises(ValueError, match="does not contain an <offer>"):
        await socket.reject_call(BinaryNode(tag="call", attrs={}, content=[]))
