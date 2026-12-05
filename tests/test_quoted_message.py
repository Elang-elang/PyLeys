from __future__ import annotations

import pytest

from pyleys.client import WhatsAppClient
from pyleys.messages import WAMessage, WAMessageKey, extract_quoted_message
from pyleys.proto import WAProto_pb2 as proto


def _reply_with_quote() -> proto.Message:
    quoted = proto.Message()
    quoted.conversation = "original"
    reply = proto.Message()
    reply.extendedTextMessage.text = "reply"
    reply.extendedTextMessage.contextInfo.stanzaId = "quoted-id"
    reply.extendedTextMessage.contextInfo.participant = "123:4@s.whatsapp.net"
    reply.extendedTextMessage.contextInfo.remoteJid = "chat@g.us"
    reply.extendedTextMessage.contextInfo.quotedMessage.CopyFrom(quoted)
    return reply


def test_extract_quoted_message_returns_key_text_and_media_caption() -> None:
    quoted = extract_quoted_message(
        _reply_with_quote(),
        chat_jid="chat@g.us",
        own_jids={"123@s.whatsapp.net"},
    )

    assert quoted is not None
    assert quoted.key == WAMessageKey("chat@g.us", "quoted-id", True, "123:4@s.whatsapp.net")
    assert quoted.text == "original"

    image = proto.Message()
    image.imageMessage.caption = "caption"
    wrapper = proto.Message()
    wrapper.ephemeralMessage.message.extendedTextMessage.text = "reply"
    wrapper.ephemeralMessage.message.extendedTextMessage.contextInfo.quotedMessage.CopyFrom(image)
    assert extract_quoted_message(wrapper).text == "caption"


def test_wamessage_exposes_quoted_message() -> None:
    message = _reply_with_quote()
    quoted = extract_quoted_message(message)
    item = WAMessage(
        WAMessageKey("chat@g.us", "reply-id", False), 1, message, quoted_message=quoted
    )

    assert item.quoted_message is quoted


def test_extract_quoted_message_returns_none_without_quote() -> None:
    message = proto.Message()
    message.conversation = "plain"
    assert extract_quoted_message(message) is None


@pytest.mark.asyncio
async def test_send_message_forwards_quoted_option() -> None:
    client = object.__new__(WhatsAppClient)
    captured: dict[str, object] = {}
    quoted = WAMessage(WAMessageKey("123@s.whatsapp.net", "quoted-id", False), 1, proto.Message())

    async def send_text(_jid: str, _text: str, **options: object) -> str:
        captured.update(options)
        return "sent"

    client._send_text_payload = send_text
    assert (
        await client.send_message("123@s.whatsapp.net", {"text": "reply"}, quoted=quoted) == "sent"
    )
    assert captured["quoted"] is quoted


@pytest.mark.asyncio
async def test_send_proto_message_builds_quoted_context_info() -> None:
    client = object.__new__(WhatsAppClient)
    client._jid_alt = {}
    client._seed_jid_alternates_from_creds = lambda: None
    captured: list[proto.Message] = []

    async def send(_jid: str, message: proto.Message, **_options: object) -> str:
        captured.append(message)
        return "sent"

    client._send_message_once = send
    quoted_proto = proto.Message()
    quoted_proto.conversation = "original"
    quoted = WAMessage(WAMessageKey("123@s.whatsapp.net", "quoted-id", False), 1, quoted_proto)
    reply = proto.Message()
    reply.conversation = "reply"

    assert (
        await client._send_proto_message(
            "123@s.whatsapp.net",
            reply,
            stanza_type="text",
            enc_extra_attrs=None,
            fanout=True,
            include_phash=False,
            wait_ack=False,
            timeout_s=1,
            quoted=quoted,
        )
        == "sent"
    )

    context = captured[0].extendedTextMessage.contextInfo
    assert captured[0].extendedTextMessage.text == "reply"
    assert context.stanzaId == "quoted-id"
    assert context.participant == "123@s.whatsapp.net"
    assert context.quotedMessage.conversation == "original"
