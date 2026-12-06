from __future__ import annotations

import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pyleys import WAClient
from pyleys.auth.creds import Contact
from pyleys.auth.state import AuthenticationState
from pyleys.auth.utils import init_auth_creds
from pyleys.client import WAClient as ClientPackageAlias
from pyleys.client import WhatsAppClient
from pyleys.messages import WAMessageKey, extract_message_text
from pyleys.socket import GroupMetadata, GroupParticipant
from pyleys.store import ChatInfo, InMemoryStore
from pyleys.utils import AsyncEventEmitter
from pyleys.wabinary.types import BinaryNode


def test_client_alias_and_auth_constructor_config_keyword() -> None:
    assert WAClient is WhatsAppClient
    assert ClientPackageAlias is WhatsAppClient
    for method_name in ("from_auth_folder", "from_auth_file", "from_auth_database"):
        signature = inspect.signature(getattr(WhatsAppClient, method_name))
        assert "config" in signature.parameters
        assert "socket" not in signature.parameters


class EmptyKeyStore:
    async def get(self, _key_type: str, ids: list[str]) -> dict[str, object]:
        return {key_id: None for key_id in ids}

    async def set(self, _data: dict[str, dict[str, object | None]]) -> None:
        return None

    async def clear(self) -> None:
        return None


class FakeSocket:
    def __init__(self) -> None:
        self.auth = SimpleNamespace(
            creds=SimpleNamespace(me=SimpleNamespace(id="999@s.whatsapp.net"))
        )
        self.events = AsyncEventEmitter()
        self.nodes = []

    async def send_node(self, node) -> None:
        self.nodes.append(node)

    async def query(self, node, *, timeout_s: float = 60.0) -> None:
        self.nodes.append(node)
        return None


@pytest.mark.asyncio
async def test_business_catalog_queries_encode_numeric_fields_as_bytes() -> None:
    client = object.__new__(WhatsAppClient)
    client.socket = FakeSocket()

    await client.get_catalog(limit=12)
    await client.get_collections(limit=23)

    catalog = client.socket.nodes[0].content[0].content
    assert [(node.tag, node.content) for node in catalog] == [
        ("limit", b"12"),
        ("width", b"100"),
        ("height", b"100"),
    ]
    collections = client.socket.nodes[1].content[0].content
    assert [(node.tag, node.content) for node in collections] == [
        ("collection_limit", b"23"),
        ("item_limit", b"23"),
        ("width", b"100"),
        ("height", b"100"),
    ]


@pytest.mark.asyncio
async def test_receipts_and_status_use_expected_wire_nodes() -> None:
    client = object.__new__(WhatsAppClient)
    client.socket = FakeSocket()

    await client.read_messages(
        [WAMessageKey("123@g.us", "msg-1", False, participant="456@s.whatsapp.net")]
    )
    await client.set_status("Online")

    receipt, status = client.socket.nodes
    assert receipt.tag == "receipt"
    assert {key: receipt.attrs[key] for key in ("to", "id", "type", "participant")} == {
        "to": "123@g.us",
        "id": "msg-1",
        "type": "read-self",
        "participant": "456@s.whatsapp.net",
    }
    assert "t" in receipt.attrs
    assert status.attrs == {"to": "@s.whatsapp.net", "type": "set", "xmlns": "status"}
    assert status.content[0].content == b"Online"


@pytest.mark.asyncio
async def test_read_status_receipt_includes_status_author() -> None:
    client = object.__new__(WhatsAppClient)
    client.socket = FakeSocket()
    await client.read_messages(
        [WAMessageKey("status@broadcast", "story-1", False, "123@s.whatsapp.net")]
    )
    receipt = client.socket.nodes[0]
    assert receipt.attrs["to"] == "status@broadcast"
    assert receipt.attrs["participant"] == "123@s.whatsapp.net"
    assert receipt.attrs["type"] == "read-self"


@pytest.mark.asyncio
async def test_status_post_uses_status_sender_key_route_and_explicit_audience() -> None:
    creds = init_auth_creds()
    creds.me = Contact(id="111111@s.whatsapp.net", lid="111111@lid")

    class Keys(EmptyKeyStore):
        def __init__(self) -> None:
            self.set_calls = []

        async def set(self, data):
            self.set_calls.append(data)

    class StatusSocket(FakeSocket):
        def __init__(self) -> None:
            super().__init__()
            self.auth = AuthenticationState(creds=creds, keys=keys)
            self.device_query = None

        async def get_usync_devices(self, jids, *, context):
            self.device_query = (jids, context)
            return ["6281234567890:1@s.whatsapp.net"]

    class Signal:
        group_jid = None

        async def encrypt_group_message(self, *, group_jid, me_jid, data):
            self.group_jid = group_jid
            return b"status-ciphertext", b"sender-key-distribution"

        async def encrypt_message(self, jid, *, data):
            return "msg", b"encrypted-distribution"

        def new_message_id(self):
            return "status-message-id"

    keys = Keys()
    socket = StatusSocket()
    client = object.__new__(WhatsAppClient)
    client.socket = socket
    client.signal = Signal()
    client.store = InMemoryStore()
    client._jid_alt = {}
    client._seed_jid_alternates_from_creds = lambda: None

    async def assert_sessions(_jids):
        return None

    client._assert_sessions = assert_sessions

    from pyleys.proto import WAProto_pb2 as proto

    message = proto.Message()
    message.imageMessage.url = "https://media.invalid/status"
    await client._send_message_once(
        "status@broadcast",
        message,
        stanza_type="media",
        enc_extra_attrs={"mediatype": "image"},
        fanout=True,
        include_phash=False,
        wait_ack=False,
        timeout_s=1,
        status_jid_list=["6281234567890@s.whatsapp.net"],
    )

    assert socket.device_query == (["6281234567890@s.whatsapp.net"], "message")
    assert client.signal.group_jid == "status@broadcast"
    assert not keys.set_calls
    assert socket.nodes[-1].attrs["to"] == "status@broadcast"
    assert "addressing_mode" not in socket.nodes[-1].attrs
    assert socket.nodes[-1].content[-1].attrs["type"] == "skmsg"


@pytest.mark.asyncio
async def test_status_jid_list_is_required_and_forwarded() -> None:
    client = object.__new__(WhatsAppClient)
    captured = []

    async def send_text(_jid, text, **options):
        captured.append((text, options))
        return "status-message-id"

    client._send_text_payload = send_text

    with pytest.raises(ValueError, match="status_jid_list"):
        await client.send_message("status@broadcast", {"text": "Story"})

    await client.send_message(
        "status@broadcast",
        {"text": "Story"},
        status_jid_list=["6281234567890@s.whatsapp.net"],
    )
    assert captured[0][1]["status_jid_list"] == ["6281234567890@s.whatsapp.net"]


@pytest.mark.asyncio
async def test_download_status_media_unwraps_view_once_message(monkeypatch) -> None:
    from pyleys.proto import WAProto_pb2 as proto

    client = object.__new__(WhatsAppClient)
    seen = {}

    async def download(**kwargs):
        seen.update(kwargs)
        yield b"status-image"

    monkeypatch.setattr("pyleys.client.messages.download_and_decrypt_media_stream", download)
    msg = proto.Message()
    msg.viewOnceMessage.message.imageMessage.mediaKey = b"k" * 32
    msg.viewOnceMessage.message.imageMessage.directPath = "/status/media"

    assert await client.download_message_media(msg, validate=False) == b"status-image"
    assert seen["direct_path"] == "/status/media"
    assert seen["media_type"] == "image"


@pytest.mark.asyncio
async def test_download_message_media_stream_kwarg_returns_async_iterator(monkeypatch) -> None:
    from pyleys.proto import WAProto_pb2 as proto

    client = object.__new__(WhatsAppClient)

    async def download(**_kwargs):
        yield b"first-"
        yield b"second"

    monkeypatch.setattr("pyleys.client.messages.download_and_decrypt_media_stream", download)
    msg = proto.Message()
    msg.imageMessage.mediaKey = b"k" * 32
    msg.imageMessage.directPath = "/media/image"

    stream = await client.download_message_media(msg, validate=False, stream=True)

    assert b"".join([chunk async for chunk in stream]) == b"first-second"


def test_status_message_metadata_and_text_survive_wrapper() -> None:
    from pyleys.messages import WAMessage, WAMessageKey, extract_message_text
    from pyleys.proto import WAProto_pb2 as proto

    message = proto.Message()
    message.viewOnceMessage.message.conversation = "story text"
    status = WAMessage(
        WAMessageKey("status@broadcast", "story-1", False, "123@s.whatsapp.net"),
        123,
        message,
    )
    assert status.is_status
    assert status.key.participant == "123@s.whatsapp.net"
    assert extract_message_text(status.message) == "story text"


@pytest.mark.asyncio
async def test_group_helpers_build_baileys_style_iq_nodes() -> None:
    client = object.__new__(WhatsAppClient)
    client.socket = FakeSocket()

    await client.create_group("PyLeys", ["123@s.whatsapp.net"])
    await client.leave_group("456@g.us")
    await client.update_group_subject("456@g.us", "Updated")
    await client.update_group_participants("456@g.us", ["123@s.whatsapp.net"], "promote")

    create, leave, subject, promote = client.socket.nodes
    assert create.attrs == {"to": "@g.us", "type": "set", "xmlns": "w:g2"}
    assert create.content[0].tag == "create"
    assert create.content[0].attrs["subject"] == "PyLeys"
    assert create.content[0].content[0].attrs["jid"] == "123@s.whatsapp.net"
    assert leave.content[0].content[0].attrs == {"id": "456@g.us"}
    assert subject.content[0].content == b"Updated"
    assert promote.content[0].tag == "promote"


@pytest.mark.asyncio
async def test_group_settings_use_baileys_wire_nodes() -> None:
    client = object.__new__(WhatsAppClient)
    client.socket = FakeSocket()

    await client.update_group_member_add_mode("456@g.us", "admin_add")
    await client.update_group_join_approval_mode("456@g.us", True)
    await client.update_group_setting("456@g.us", "announcement")
    await client.update_group_setting("456@g.us", "locked")

    add_mode, approval, announce, locked = client.socket.nodes
    assert add_mode.content[0].tag == "member_add_mode"
    assert add_mode.content[0].content == "admin_add"
    assert approval.content[0].content[0].attrs == {"state": "on"}
    assert announce.content[0].tag == "announcement"
    assert locked.content[0].tag == "locked"


@pytest.mark.asyncio
async def test_send_proto_message_wraps_view_once_and_adds_mentions() -> None:
    client = object.__new__(WhatsAppClient)
    client._jid_alt = {}
    client._seed_jid_alternates_from_creds = lambda: None
    captured = []

    async def send(_jid, message, **_options):
        captured.append(message)
        return "sent"

    client._send_message_once = send
    from pyleys.proto import WAProto_pb2 as proto

    message = proto.Message()
    message.imageMessage.caption = "hello @123"
    message.imageMessage.viewOnce = True
    message.messageContextInfo.messageSecret = b"s" * 32
    assert (
        await client._send_proto_message(
            "456@g.us",
            message,
            stanza_type="media",
            enc_extra_attrs={"mediatype": "image"},
            fanout=True,
            include_phash=False,
            wait_ack=False,
            timeout_s=1,
            mentions=["123@s.whatsapp.net"],
            view_once=True,
        )
        == "sent"
    )
    payload = captured[0].viewOnceMessage.message.imageMessage
    assert payload.caption == "hello @123"
    assert payload.viewOnce is True
    assert list(payload.contextInfo.mentionedJid) == ["123@s.whatsapp.net"]
    assert captured[0].messageContextInfo.messageSecret == b"s" * 32
    assert not captured[0].viewOnceMessage.message.HasField("messageContextInfo")

    decoded = proto.Message.FromString(captured[0].SerializeToString())
    assert decoded.HasField("viewOnceMessage")
    assert len(decoded.messageContextInfo.messageSecret) == 32


@pytest.mark.asyncio
async def test_send_event_invite_uses_server_event_id_and_field_122() -> None:
    client = object.__new__(WhatsAppClient)
    captured = []

    async def send(_jid, message, **_options):
        captured.append(message)
        return "sent"

    client._send_proto_message = send
    with pytest.raises(ValueError, match="server-generated event_id"):
        await client.send_message(
            "123@s.whatsapp.net", {"event_invite": {"event_title": "Meetup", "start_time": 1}}
        )
    assert (
        await client.send_message(
            "123@s.whatsapp.net",
            {
                "event_invite": {
                    "event_id": "server-event-id",
                    "event_title": "Meetup",
                    "start_time": 1_800_000_000,
                    "location_name": "Cirebon",
                }
            },
        )
        == "sent"
    )
    encoded = captured[0].SerializeToString()
    assert b"\xd2\x07" in encoded  # top-level Message field 122
    decoded = type(captured[0]).FromString(encoded)
    assert decoded.eventInviteMessage.eventId == "server-event-id"
    assert decoded.eventInviteMessage.locationName == "Cirebon"


@pytest.mark.asyncio
async def test_send_sticker_with_audio_uploads_and_encodes_both_media_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from pyleys.media import ffmpeg

    monkeypatch.setattr(ffmpeg, "_toolchain", lambda: None)

    client = object.__new__(WhatsAppClient)
    uploads = []
    sent = []

    async def upload_media(*, media_type, enc, timeout_s):
        uploads.append((media_type, enc, timeout_s))
        return SimpleNamespace(
            media_url=f"https://media/{media_type}", direct_path=f"/{media_type}"
        )

    async def send(_jid, message, **_options):
        sent.append(message)
        return "sent"

    client._upload_encrypted_media = upload_media
    client._send_proto_message = send
    with pytest.raises(ValueError, match="64 levels"):
        await client.send_message(
            "123@s.whatsapp.net",
            {"sticker": b"webp", "audio": b"ogg", "seconds": 2, "waveform": b"bad"},
        )
    assert (
        await client.send_message(
            "123@s.whatsapp.net",
            {
                "sticker": b"RIFF....WEBPVP8 ",
                "audio": b"OggS test opus payload",
                "seconds": 2,
                "waveform": bytes(range(64)),
                "is_animated": True,
                "is_lottie": True,
                "accessibility_label": "test sticker",
                "ai_creator": True,
            },
        )
        == "sent"
    )
    assert [item[0] for item in uploads] == ["sticker", "audio"]
    assert all(item[2] == 30.0 for item in uploads)
    sticker = sent[0].stickerMessage
    assert sticker.isAnimated is True
    assert sticker.isLottie is True
    assert sticker.accessibilityLabel == "test sticker"
    assert sticker.isAiSticker is True
    assert sticker.audioMessage.mimetype == "audio/ogg; codecs=opus"
    assert sticker.audioMessage.ptt is True
    assert sticker.audioMessage.seconds == 2
    assert sticker.audioMessage.waveform == bytes(range(64))
    decoded = type(sent[0]).FromString(sent[0].SerializeToString())
    assert decoded.stickerMessage.audioMessage.directPath == "/audio"


@pytest.mark.asyncio
async def test_send_message_forwards_view_once_for_image_video_and_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pyleys.media import ffmpeg

    monkeypatch.setattr(ffmpeg, "_toolchain", lambda: None)
    client = object.__new__(WhatsAppClient)
    captured = {}

    async def capture(kind, _jid, _data, **options):
        captured[kind] = options
        return kind

    def builder(kind):
        async def send(_jid, _data, **options):
            return await capture(kind, _jid, _data, **options)

        return send

    for kind in ("image", "video", "audio"):
        setattr(client, f"_send_{kind}_payload", builder(kind))
        assert await client.send_message("123@g.us", {kind: b"media", "view_once": True}) == kind

    assert all(options["view_once"] is True for options in captured.values())


@pytest.mark.asyncio
async def test_send_message_requires_a_message_mapping() -> None:
    client = object.__new__(WhatsAppClient)
    with pytest.raises(TypeError, match="message mapping"):
        await client.send_message("123@s.whatsapp.net", "hello")


@pytest.mark.asyncio
async def test_sticker_mapping_applies_pack_metadata_and_proto_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pyleys.media import ffmpeg

    monkeypatch.setattr(ffmpeg, "_toolchain", lambda: None)
    client = object.__new__(WhatsAppClient)
    captured = {}

    async def send(_jid, data, **options):
        captured["data"] = data
        captured.update(options)
        return "sent"

    client._send_sticker_payload = send
    vp8l = b"VP8L" + (5).to_bytes(4, "little") + b"\x2f\0\0\0\0\0"
    body = b"WEBP" + vp8l
    webp = b"RIFF" + len(body).to_bytes(4, "little") + body
    sticker_path = tmp_path / "sticker.webp"
    sticker_path.write_bytes(webp)
    assert (
        await client.send_message(
            "123@s.whatsapp.net",
            {
                "sticker": sticker_path,
                "audio": b"audio",
                "creator": "PyLeys",
                "name_pack": "Test pack",
                "ai_creator": True,
                "is_lottie": True,
                "accessibility_label": "test sticker",
            },
        )
        == "sent"
    )

    assert b"sticker-pack-publisher" in captured["data"]
    assert captured["audio_data"] == b"audio"
    assert captured["ai_creator"] is True
    assert captured["is_lottie"] is True
    assert captured["accessibility_label"] == "test sticker"


@pytest.mark.asyncio
async def test_sticker_metadata_rejects_oversized_local_file(tmp_path: Path) -> None:
    client = object.__new__(WhatsAppClient)
    sticker_path = tmp_path / "large.webp"
    with sticker_path.open("wb") as sticker_file:
        sticker_file.truncate(8 * 1024 * 1024 + 1)

    with pytest.raises(ValueError, match="8 MiB"):
        await client.send_message(
            "123@s.whatsapp.net",
            {"sticker": sticker_path, "creator": "PyLeys", "is_lottie": True},
        )


@pytest.mark.asyncio
async def test_send_contacts_validates_pairs_before_dispatch() -> None:
    client = object.__new__(WhatsAppClient)
    sent = {}

    async def send(_jid, contacts, **options):
        sent["contacts"] = contacts
        sent.update(options)
        return "sent"

    client._send_contacts_payload = send
    assert (
        await client.send_message(
            "123@s.whatsapp.net",
            {"contacts": [("Alice", "BEGIN:VCARD")], "display_name": "Team"},
        )
        == "sent"
    )
    assert sent["contacts"] == [("Alice", "BEGIN:VCARD")]
    assert sent["display_name"] == "Team"

    with pytest.raises(TypeError, match="display_name, vcard"):
        await client.send_message("123@s.whatsapp.net", {"contacts": ["invalid"]})


@pytest.mark.asyncio
async def test_relay_message_forwards_proto_and_relay_options() -> None:
    from pyleys.proto import WAProto_pb2 as proto

    client = object.__new__(WhatsAppClient)
    captured = {}

    async def send(_jid, message, **options):
        captured["message"] = message
        captured.update(options)
        return "sent"

    client._send_proto_message = send
    message = proto.Message(conversation="raw proto")
    assert await client.relay_message("123@s.whatsapp.net", message, fanout=False) == "sent"
    assert captured["message"] is message
    assert captured["fanout"] is False


@pytest.mark.asyncio
async def test_send_media_accepts_a_local_path_string(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pyleys.media import ffmpeg

    monkeypatch.setattr(ffmpeg, "_toolchain", lambda: None)
    client = object.__new__(WhatsAppClient)
    source = tmp_path / "photo.png"
    source.write_bytes(b"image bytes")
    captured = {}

    async def send(_jid, data, **options):
        captured["data"] = data
        captured.update(options)
        return "sent"

    client._send_image_payload = send
    assert await client.send_message("123@s.whatsapp.net", {"image": str(source)}) == "sent"
    assert isinstance(captured["data"], Path)
    assert captured["data"].read_bytes() == b"image bytes"
    assert captured["mimetype"] == "image/png"


@pytest.mark.asyncio
async def test_media_payload_builders_mark_view_once_inside_wrappers() -> None:
    from pyleys.client import MediaUpload

    client = object.__new__(WhatsAppClient)
    client._jid_alt = {}
    client._seed_jid_alternates_from_creds = lambda: None
    captured = []

    async def upload_media(**_options):
        return MediaUpload(media_url="https://media.invalid/file", direct_path="/file")

    async def send_message(_jid, message, **_options):
        captured.append(message)
        return "sent"

    client._upload_encrypted_media = upload_media
    client._send_message_once = send_message

    await client._send_image_payload("123@s.whatsapp.net", b"image", view_once=True)
    await client._send_video_payload("123@s.whatsapp.net", b"video", seconds=1, view_once=True)
    await client._send_audio_payload("123@s.whatsapp.net", b"audio", seconds=1, view_once=True)
    await client._send_voice_note_payload("123@s.whatsapp.net", b"audio", seconds=1, view_once=True)

    for message, media_field in zip(
        captured, ("imageMessage", "videoMessage", "audioMessage", "audioMessage"), strict=True
    ):
        assert message.HasField("viewOnceMessage")
        inner = message.viewOnceMessage.message
        assert getattr(inner, media_field).viewOnce is True
        assert len(message.messageContextInfo.messageSecret) == 32


@pytest.mark.asyncio
async def test_mention_all_resolves_group_participants() -> None:
    client = object.__new__(WhatsAppClient)
    creds = init_auth_creds()
    creds.me = Contact(id="6285794219177:1@s.whatsapp.net", lid="own@lid")
    client.socket = FakeSocket()
    client.socket.auth = AuthenticationState(creds=creds, keys=EmptyKeyStore())
    client._jid_alt = {}
    client.socket.group_metadata = lambda _jid: _metadata()
    captured = []

    async def _metadata() -> GroupMetadata:
        return GroupMetadata(
            id="123@g.us",
            participants=[
                GroupParticipant(id="own@lid"),
                GroupParticipant(id="second@lid", phone_number="6285194288295@s.whatsapp.net"),
            ],
        )

    async def send_text(_jid, text, *, mentions, **_options):
        captured.append((text, mentions))
        return "sent"

    client._send_text_payload = send_text
    assert await client.send_message("123@g.us", {"text": "hello"}, mention_all=True) == "sent"
    assert captured == [("hello @6285194288295", ["second@lid"])]


@pytest.mark.asyncio
async def test_profile_picture_query_nests_privacy_token_and_skips_own_token() -> None:
    creds = init_auth_creds()
    creds.me = Contact(id="123@s.whatsapp.net", lid="self@lid")

    class Keys(EmptyKeyStore):
        async def get(self, key_type: str, ids: list[str]) -> dict[str, object]:
            assert key_type == "tctoken"
            return {key_id: {"token": b"privacy-token", "timestamp": "123"} for key_id in ids}

    class QuerySocket(FakeSocket):
        def __init__(self) -> None:
            super().__init__()
            self.auth = AuthenticationState(creds=creds, keys=Keys())

        async def query(self, node, *, timeout_s: float = 60.0) -> BinaryNode:
            self.nodes.append(node)
            return BinaryNode(
                tag="iq",
                attrs={},
                content=[BinaryNode(tag="picture", attrs={"url": "https://pic"})],
            )

    client = object.__new__(WhatsAppClient)
    client.socket = QuerySocket()
    client._jid_alt = {}

    assert (
        await client.profile_picture_url("123@s.whatsapp.net", update_store=False) == "https://pic"
    )
    own_picture = client.socket.nodes[-1].content[0]
    assert own_picture.content is None

    assert (
        await client.profile_picture_url("456@s.whatsapp.net", update_store=False) == "https://pic"
    )
    other_picture = client.socket.nodes[-1].content[0]
    assert other_picture.content[0].tag == "tctoken"
    assert other_picture.content[0].attrs == {"t": "123"}


@pytest.mark.asyncio
async def test_message_operations_share_send_message_and_build_protocol_payloads() -> None:
    client = object.__new__(WhatsAppClient)
    captured = []

    async def send(_jid, message, **_options):
        captured.append(message)
        return "sent"

    client._send_proto_message = send
    key = WAMessageKey("123@s.whatsapp.net", "target", False)

    assert (
        await client.send_message(key.remote_jid, {"reaction": {"key": key, "text": "👍"}})
        == "sent"
    )
    assert (
        await client.send_message(key.remote_jid, {"edit": {"key": key, "text": "changed"}})
        == "sent"
    )
    assert await client.send_message(key.remote_jid, {"delete": key}) == "sent"
    assert await client.send_message(key.remote_jid, {"pin": key, "type": 1}) == "sent"
    assert captured[0].reactionMessage.text == "👍"
    assert captured[0].reactionMessage.key.id == "target"
    assert captured[1].protocolMessage.type == captured[1].protocolMessage.MESSAGE_EDIT
    assert captured[1].protocolMessage.editedMessage.conversation == "changed"
    assert captured[2].protocolMessage.type == captured[2].protocolMessage.REVOKE
    assert captured[3].pinInChatMessage.type == captured[3].pinInChatMessage.PIN_FOR_ALL
    assert captured[3].pinInChatMessage.key.id == "target"
    assert captured[3].messageContextInfo.messageAddOnDurationInSecs == 86400

    with pytest.raises(ValueError, match="pin time"):
        await client.send_message(key.remote_jid, {"pin": key, "type": 1, "time": 7})


@pytest.mark.asyncio
async def test_send_message_can_create_single_select_poll() -> None:
    client = object.__new__(WhatsAppClient)
    captured = []

    async def send(_jid, message, **_options):
        captured.append(message)
        return "poll-id"

    client._send_proto_message = send
    assert (
        await client.send_message(
            "123@g.us",
            {"poll": {"name": "Lunch?", "options": ["Rice", "Noodles"], "selectable_count": 1}},
        )
        == "poll-id"
    )
    poll = captured[0].pollCreationMessageV3
    assert poll.name == "Lunch?"
    assert [option.optionName for option in poll.options] == ["Rice", "Noodles"]
    assert len(captured[0].messageContextInfo.messageSecret) == 32


@pytest.mark.asyncio
async def test_send_message_builds_classic_buttons_lists_native_flow_and_templates() -> None:
    client = object.__new__(WhatsAppClient)
    captured = []

    async def send(_jid, message, **options):
        captured.append((message, options))
        return "sent"

    client._send_proto_message = send
    jid = "123@s.whatsapp.net"
    await client.send_message(
        jid, {"buttons": {"text": "Pick", "buttons": [{"text": "Yes", "id": "yes"}]}}
    )
    await client.send_message(
        jid,
        {
            "list": {
                "description": "Pick",
                "button_text": "Open",
                "sections": [{"title": "A", "rows": [{"title": "One", "row_id": "one"}]}],
            }
        },
    )
    await client.send_message(
        jid,
        {
            "native_flow": {
                "text": "Pick",
                "buttons": [
                    {"name": "quick_reply", "params": {"display_text": "Yes", "id": "yes"}}
                ],
            }
        },
    )
    await client.send_message(
        jid,
        {
            "template_buttons": {
                "text": "Pick",
                "buttons": [{"type": "reply", "text": "Yes", "id": "yes"}],
            }
        },
    )

    buttons, _ = captured[0]
    assert buttons.buttonsMessage.contentText == "Pick"
    assert buttons.buttonsMessage.buttons[0].buttonId == "yes"
    assert captured[1][0].listMessage.sections[0].rows[0].rowId == "one"
    list_biz = captured[1][1]["additional_nodes"][0]
    assert list_biz.tag == "biz"
    assert [(node.tag, node.attrs) for node in list_biz.content[:1]] == [
        ("list", {"v": "2", "type": "product_list"})
    ]
    assert list_biz.content[1].tag == "quality_control"
    flow, flow_options = captured[2]
    assert flow.interactiveMessage.nativeFlowMessage.buttons[0].name == "quick_reply"
    assert (
        '"display_text":"Yes"'
        in flow.interactiveMessage.nativeFlowMessage.buttons[0].buttonParamsJson
    )
    assert flow_options["additional_nodes"][0].tag == "biz"
    assert (
        captured[3][0]
        .templateMessage.hydratedFourRowTemplate.hydratedButtons[0]
        .quickReplyButton.id
        == "yes"
    )


@pytest.mark.asyncio
async def test_send_message_builds_carousel_and_rich_html() -> None:
    client = object.__new__(WhatsAppClient)
    captured = []

    async def send(_jid, message, **options):
        captured.append((message, options))
        return "sent"

    client._send_proto_message = send
    jid = "123@s.whatsapp.net"
    cards = [
        {
            "header": {
                "has_media_attachment": True,
                "image_message": {"url": "https://example.test/a.jpg"},
            },
            "body": {"text": "A"},
        },
        {
            "header": {
                "has_media_attachment": True,
                "video_message": {"url": "https://example.test/b.mp4"},
            },
            "body": {"text": "B"},
        },
    ]
    await client.send_message(jid, {"carousel": {"body": "Cards", "cards": cards}})
    with pytest.warns(UserWarning, match="may not work on some devices or WhatsApp versions"):
        await client.send_message(
            jid,
            {
                "rich_html": {
                    "title": "Card",
                    "html": "<button>Tap</button>",
                    "force_forwarded": True,
                }
            },
        )

    carousel, carousel_options = captured[0]
    assert len(carousel.interactiveMessage.carouselMessage.cards) == 2
    assert carousel_options["stanza_type"] == "text"
    rich = captured[1][0]
    rich_response = rich.botForwardedMessage.message.richResponseMessage
    decoded = json.loads(rich_response.unifiedResponse.data)
    assert decoded["sections"][0]["view_model"]["primitive"]["payload"] == "<button>Tap</button>"
    assert rich.messageContextInfo.botMetadata.messageDisclaimerText == "Card"
    assert rich_response.contextInfo.isForwarded is True
    assert rich_response.contextInfo.forwardingScore == 1


def test_extract_message_text_reads_interactive_replies() -> None:
    from pyleys.proto import WAProto_pb2 as proto

    button = proto.Message()
    button.buttonsResponseMessage.selectedDisplayText = "Yes"
    listing = proto.Message()
    listing.listResponseMessage.title = "Help"
    native = proto.Message()
    native.interactiveResponseMessage.nativeFlowResponseMessage.paramsJson = '{"id":"continue"}'

    assert extract_message_text(button) == "Yes"
    assert extract_message_text(listing) == "Help"
    assert extract_message_text(native) == "continue"


def test_client_restores_cached_pn_lid_aliases_for_signal_lookup() -> None:
    store = InMemoryStore()
    store.upsert_chat(
        ChatInfo(
            jid="162410581237844@lid",
            pn_jid="6285194288295@s.whatsapp.net",
        )
    )
    client = WhatsAppClient(
        auth=AuthenticationState(creds=init_auth_creds(), keys=EmptyKeyStore()),
        store=store,
    )

    assert client._alt_jid_preserve_device("162410581237844:7@lid") == (
        "6285194288295:7@s.whatsapp.net"
    )
