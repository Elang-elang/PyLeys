from __future__ import annotations

import pytest

from pyleys import MessageBuilder as RootMessageBuilder
from pyleys.client import WhatsAppClient
from pyleys.messages import (
    AudioMessage,
    ButtonMessage,
    CarouselMessage,
    ContactMessage,
    ContactsMessage,
    DeleteMessage,
    DocumentMessage,
    EditMessage,
    EventInviteMessage,
    EventMessage,
    ImageMessage,
    InteractiveMessage,
    ListMessage,
    LocationMessage,
    MessageBuilder,
    NativeFlowMessage,
    PinMessage,
    PollMessage,
    ProductMessage,
    RawMessage,
    ReactionMessage,
    RichHtmlMessage,
    RichResponseMessage,
    StickerMessage,
    TemplateButtonsMessage,
    TextMessage,
    VideoMessage,
    VoiceNoteMessage,
    WAMessageKey,
)
from pyleys.proto import WAProto_pb2 as proto

KEY = WAMessageKey("123@s.whatsapp.net", "msg-id", False)


def test_text_and_media_builders() -> None:
    assert TextMessage("hello").mentions("1@s.whatsapp.net").mention_all(False).build() == {
        "text": "hello",
        "mentions": ["1@s.whatsapp.net"],
        "mention_all": False,
    }
    assert ImageMessage(b"image").caption("caption").view_once().build() == {
        "image": b"image",
        "caption": "caption",
        "view_once": True,
    }
    assert AudioMessage(b"audio").seconds(2).ptt().build() == {
        "audio": b"audio",
        "seconds": 2,
        "ptt": True,
    }
    assert VoiceNoteMessage(b"voice").waveform(bytes(64)).build() == {
        "voice_note": b"voice",
        "waveform": bytes(64),
    }
    assert VideoMessage(b"video").seconds(3).gif_playback().size(10, 20).build() == {
        "video": b"video",
        "seconds": 3,
        "gif_playback": True,
        "width": 10,
        "height": 20,
    }
    assert DocumentMessage(b"document").filename("a.pdf").title("A").page_count(2).build() == {
        "document": b"document",
        "filename": "a.pdf",
        "title": "A",
        "page_count": 2,
    }
    assert StickerMessage(b"sticker").is_animated().size(10, 20).build() == {
        "sticker": b"sticker",
        "is_animated": True,
        "width": 10,
        "height": 20,
    }
    assert StickerMessage(
        b"sticker", audio=b"audio", seconds=2, waveform=bytes(64)
    ).size(10, 20).build() == {
        "sticker": b"sticker",
        "audio": b"audio",
        "seconds": 2,
        "waveform": bytes(64),
        "width": 10,
        "height": 20,
    }


def test_interactive_and_rich_builders() -> None:
    assert ButtonMessage().text("Pick").header("Menu").footer("End").button(
        "Yes", "yes"
    ).build() == {
        "buttons": {
            "text": "Pick",
            "header": "Menu",
            "footer": "End",
            "buttons": [{"text": "Yes", "id": "yes"}],
        }
    }
    assert ListMessage("Pick", "Open").title("A").footer("End").section(
        "Food", [{"title": "Rice", "row_id": "rice"}]
    ).build() == {
        "list": {
            "description": "Pick",
            "button_text": "Open",
            "title": "A",
            "footer": "End",
            "sections": [{"title": "Food", "rows": [{"title": "Rice", "row_id": "rice"}]}],
        }
    }
    assert NativeFlowMessage("Pick").header("Menu").footer("End").button(
        "quick_reply", {"display_text": "Yes", "id": "yes"}
    ).build() == {
        "native_flow": {
            "text": "Pick",
            "header": "Menu",
            "footer": "End",
            "buttons": [{"name": "quick_reply", "params": {"display_text": "Yes", "id": "yes"}}],
        }
    }
    assert TemplateButtonsMessage("Pick").title("Menu").footer("End").reply(
        "Yes", "yes"
    ).build() == {
        "template_buttons": {
            "text": "Pick",
            "title": "Menu",
            "footer": "End",
            "buttons": [{"type": "reply", "text": "Yes", "id": "yes"}],
        }
    }
    assert InteractiveMessage({"nativeFlowMessage": {}}).build() == {
        "interactive": {"nativeFlowMessage": {}}
    }
    assert CarouselMessage("Cards").footer("End").card({"body": {"text": "A"}}).build() == {
        "carousel": {
            "body": "Cards",
            "footer": "End",
            "cards": [{"body": {"text": "A"}}],
        }
    }
    assert RichHtmlMessage("<b>Hi</b>").title("Card").trusted_sources(
        "a"
    ).force_forwarded().build() == {
        "rich_html": {
            "html": "<b>Hi</b>",
            "title": "Card",
            "trusted_sources": ["a"],
            "force_forwarded": True,
        }
    }
    assert RichResponseMessage([{"view_model": {}}]).title("Card").submessage(
        {"body": {}}
    ).build() == {
        "rich_response": {
            "sections": [{"view_model": {}}],
            "title": "Card",
            "submessages": [{"body": {}}],
        }
    }


def test_action_business_and_event_builders() -> None:
    assert LocationMessage(-6.2, 106.8).name("Office").address("Jakarta").comment("Hi").build() == {
        "location": {
            "latitude": -6.2,
            "longitude": 106.8,
            "name": "Office",
            "address": "Jakarta",
            "comment": "Hi",
        }
    }
    assert ContactMessage("Alice", "BEGIN:VCARD").build() == {
        "contact": {"display_name": "Alice", "vcard": "BEGIN:VCARD"}
    }
    assert ContactsMessage().display_name("Team").contact("Alice", "BEGIN:VCARD").build() == {
        "contacts": [("Alice", "BEGIN:VCARD")],
        "display_name": "Team",
    }
    assert ReactionMessage(KEY, "ok").build() == {"reaction": {"key": KEY, "text": "ok"}}
    assert EditMessage(KEY, "fixed").build() == {"edit": {"key": KEY, "text": "fixed"}}
    assert DeleteMessage(KEY).build() == {"delete": KEY}
    assert PinMessage(KEY, type=2, time=86400).build() == {
        "pin": {"key": KEY, "type": 2, "time": 86400}
    }
    assert PollMessage("Lunch?", ["Rice"]).option("Noodles").selectable_count(1).build() == {
        "poll": {"name": "Lunch?", "options": ["Rice", "Noodles"], "selectable_count": 1}
    }
    assert EventMessage("Meetup", 1_800_000_000).location(-6.2, 106.8).reminder(60).build() == {
        "event": {
            "name": "Meetup",
            "start_time": 1_800_000_000,
            "location": {"latitude": -6.2, "longitude": 106.8},
            "has_reminder": True,
            "reminder_offset_sec": 60,
        }
    }
    assert EventInviteMessage("event-id", "Meetup", 1_800_000_000).location_name(
        "Jakarta"
    ).build() == {
        "event_invite": {
            "event_id": "event-id",
            "event_title": "Meetup",
            "start_time": 1_800_000_000,
            "location_name": "Jakarta",
        }
    }
    assert ProductMessage("p1", "Product", "IDR", 1000, b"image", "biz@s.whatsapp.net").body(
        "Body"
    ).build() == {
        "product": {
            "product": {
                "product_id": "p1",
                "title": "Product",
                "currency_code": "IDR",
                "price_amount1000": 1000,
                "product_image": b"image",
            },
            "business_owner_jid": "biz@s.whatsapp.net",
            "body": "Body",
        }
    }
    raw = proto.Message()
    raw.conversation = "raw"
    assert RawMessage(raw).build() == {"raw_message": raw}


def test_message_builder_helpers_return_send_message_payloads() -> None:
    assert RootMessageBuilder is MessageBuilder
    assert MessageBuilder.text("hello", quoted=KEY) == {"text": "hello", "quoted": KEY}
    assert MessageBuilder.image(b"image", caption="caption") == {
        "image": b"image",
        "caption": "caption",
    }
    assert MessageBuilder.buttons("Pick", [{"text": "Yes", "id": "yes"}], header="Menu") == {
        "buttons": {
            "text": "Pick",
            "buttons": [{"text": "Yes", "id": "yes"}],
            "header": "Menu",
        }
    }
    assert MessageBuilder.list(
        "Pick",
        "Open",
        [{"title": "A", "rows": [{"title": "One", "row_id": "one"}]}],
    ) == {
        "list": {
            "description": "Pick",
            "button_text": "Open",
            "sections": [{"title": "A", "rows": [{"title": "One", "row_id": "one"}]}],
        }
    }
    event = MessageBuilder.event(
        "Meetup",
        1_800_000_000,
        description="Desc",
        location={"latitude": -6.2, "longitude": 106.8},
        has_reminder=True,
        reminder_offset_sec=60,
    )
    assert event["event"]["description"] == "Desc"
    assert event["event"]["location"] == {"latitude": -6.2, "longitude": 106.8}
    invite = MessageBuilder.event_invite(
        "event-id",
        "Meetup",
        1_800_000_000,
        location_name="Jakarta",
    )
    assert invite["event_invite"]["location_name"] == "Jakarta"
    product = MessageBuilder.product(
        "p1",
        "Product",
        "IDR",
        1000,
        b"image",
        "biz@s.whatsapp.net",
        description="Desc",
        body="Body",
    )
    assert product["product"]["product"]["description"] == "Desc"
    assert product["product"]["body"] == "Body"
    sticker_audio = MessageBuilder.sticker(
        b"sticker",
        audio=b"audio",
        seconds=2,
        waveform=bytes(64),
        is_animated=True,
        width=10,
        height=20,
    )
    assert sticker_audio["sticker"] == b"sticker"
    assert sticker_audio["audio"] == b"audio"
    assert sticker_audio["is_animated"] is True
    assert sticker_audio["width"] == 10


def test_every_message_builder_helper_returns_its_content_kind() -> None:
    assert MessageBuilder.audio(b"audio")["audio"] == b"audio"
    assert MessageBuilder.voice_note(b"voice")["voice_note"] == b"voice"
    assert MessageBuilder.video(b"video")["video"] == b"video"
    assert MessageBuilder.document(b"document")["document"] == b"document"
    assert MessageBuilder.sticker(b"sticker")["sticker"] == b"sticker"
    assert MessageBuilder.location(-6.2, 106.8, name="Office")["location"] == {
        "latitude": -6.2,
        "longitude": 106.8,
        "name": "Office",
    }
    assert MessageBuilder.contact("Alice", "BEGIN:VCARD")["contact"] == {
        "display_name": "Alice",
        "vcard": "BEGIN:VCARD",
    }
    assert MessageBuilder.contacts([("Alice", "BEGIN:VCARD")], display_name="Team")["contacts"] == [
        ("Alice", "BEGIN:VCARD")
    ]
    assert MessageBuilder.reaction(KEY, "ok") == {"reaction": {"key": KEY, "text": "ok"}}
    assert MessageBuilder.edit(KEY, "fixed") == {"edit": {"key": KEY, "text": "fixed"}}
    assert MessageBuilder.delete(KEY) == {"delete": KEY}
    assert MessageBuilder.pin(KEY, type=2) == {"pin": {"key": KEY, "type": 2}}
    assert MessageBuilder.poll("Lunch?", ["Rice"], selectable_count=1) == {
        "poll": {"name": "Lunch?", "options": ["Rice"], "selectable_count": 1}
    }
    assert MessageBuilder.native_flow("Pick", [{"name": "quick_reply", "params": {}}]) == {
        "native_flow": {"text": "Pick", "buttons": [{"name": "quick_reply", "params": {}}]}
    }
    assert MessageBuilder.template_buttons(
        "Pick", [{"type": "reply", "text": "Yes", "id": "yes"}]
    ) == {
        "template_buttons": {
            "text": "Pick",
            "buttons": [{"type": "reply", "text": "Yes", "id": "yes"}],
        }
    }
    assert MessageBuilder.interactive({"nativeFlowMessage": {}}) == {
        "interactive": {"nativeFlowMessage": {}}
    }
    assert MessageBuilder.carousel("Cards", [{"body": {"text": "A"}}]) == {
        "carousel": {"body": "Cards", "cards": [{"body": {"text": "A"}}]}
    }
    assert MessageBuilder.rich_html("<b>Hi</b>", title="Card") == {
        "rich_html": {"html": "<b>Hi</b>", "title": "Card"}
    }
    assert MessageBuilder.rich_response([{"view_model": {}}]) == {
        "rich_response": {"sections": [{"view_model": {}}]}
    }
    raw = proto.Message()
    raw.conversation = "raw"
    assert MessageBuilder.raw_message(raw) == {"raw_message": raw}


@pytest.mark.asyncio
async def test_builder_payload_is_accepted_by_send_message() -> None:
    client = object.__new__(WhatsAppClient)
    captured: list[tuple[proto.Message, dict[str, object]]] = []

    async def send(_jid: str, message: proto.Message, **options: object) -> str:
        captured.append((message, options))
        return "sent"

    client._send_proto_message = send
    payload = MessageBuilder.buttons(
        "Pick",
        [{"text": "Yes", "id": "yes"}],
        quoted=KEY,
    )

    assert await client.send_message("123@s.whatsapp.net", payload) == "sent"
    assert captured[0][0].buttonsMessage.buttons[0].buttonId == "yes"
    assert captured[0][1]["quoted"] is KEY
