"""Fluent builders that produce ``send_message()`` payloads."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self, cast

from .wa_message import QuotedMessage, WAMessage, WAMessageKey

if TYPE_CHECKING:
    from ..types import MessageContent

MediaInput = bytes | bytearray | memoryview | Path
Quoted = WAMessage | QuotedMessage | WAMessageKey


class _MessageBuilder:
    _kind = ""

    def __init__(self, content: Any, options: Mapping[str, Any] | None = None) -> None:
        self._content = content
        self._options = dict(options or {})

    def options(self, **options: Any) -> Self:
        """Set advanced ``SendOptions`` fields."""
        self._options.update(options)
        return self

    def quoted(self, message: Quoted) -> Self:
        self._options["quoted"] = message
        return self

    def _field(self, key: str, value: Any) -> Self:
        self._content[key] = value
        return self

    def _set_option(self, key: str, value: Any) -> Self:
        self._options[key] = value
        return self

    def _append(self, key: str, value: Any) -> Self:
        self._content.setdefault(key, []).append(value)
        return self

    def build(self) -> MessageContent:
        """Return a fresh mapping accepted by ``send_message()``."""
        return cast("MessageContent", {self._kind: self._content, **self._options})


class TextMessage(_MessageBuilder):
    _kind = "text"

    def __init__(self, text: str, **options: Any) -> None:
        super().__init__(text, options)

    def mentions(self, *jids: str) -> Self:
        return self._set_option("mentions", list(jids))

    def mention_all(self, enabled: bool = True) -> Self:
        return self._set_option("mention_all", enabled)


class _MediaMessage(_MessageBuilder):
    def caption(self, text: str) -> Self:
        return self._set_option("caption", text)

    def mimetype(self, value: str) -> Self:
        return self._set_option("mimetype", value)

    def view_once(self, enabled: bool = True) -> Self:
        return self._set_option("view_once", enabled)

    def mentions(self, *jids: str) -> Self:
        return self._set_option("mentions", list(jids))

    def mention_all(self, enabled: bool = True) -> Self:
        return self._set_option("mention_all", enabled)


class ImageMessage(_MediaMessage):
    _kind = "image"

    def __init__(self, image: MediaInput, **options: Any) -> None:
        super().__init__(image, options)


class AudioMessage(_MediaMessage):
    _kind = "audio"

    def __init__(self, audio: MediaInput, **options: Any) -> None:
        super().__init__(audio, options)

    def seconds(self, value: int) -> Self:
        return self._set_option("seconds", value)

    def ptt(self, enabled: bool = True) -> Self:
        return self._set_option("ptt", enabled)


class VoiceNoteMessage(_MediaMessage):
    _kind = "voice_note"

    def __init__(self, audio: MediaInput, **options: Any) -> None:
        super().__init__(audio, options)

    def seconds(self, value: int) -> Self:
        return self._set_option("seconds", value)

    def waveform(self, value: bytes) -> Self:
        return self._set_option("waveform", value)


class VideoMessage(_MediaMessage):
    _kind = "video"

    def __init__(self, video: MediaInput, **options: Any) -> None:
        super().__init__(video, options)

    def seconds(self, value: int) -> Self:
        return self._set_option("seconds", value)

    def gif_playback(self, enabled: bool = True) -> Self:
        return self._set_option("gif_playback", enabled)

    def size(self, width: int, height: int) -> Self:
        self._set_option("width", width)
        return self._set_option("height", height)

    def jpeg_thumbnail(self, value: bytes) -> Self:
        return self._set_option("jpeg_thumbnail", value)


class DocumentMessage(_MediaMessage):
    _kind = "document"

    def __init__(self, document: MediaInput, **options: Any) -> None:
        super().__init__(document, options)

    def filename(self, value: str) -> Self:
        return self._set_option("filename", value)

    def title(self, value: str) -> Self:
        return self._set_option("title", value)

    def page_count(self, value: int) -> Self:
        return self._set_option("page_count", value)


class StickerMessage(_MediaMessage):
    _kind = "sticker"

    def __init__(self, sticker: MediaInput, **options: Any) -> None:
        super().__init__(sticker, options)

    def is_animated(self, enabled: bool = True) -> Self:
        return self._set_option("is_animated", enabled)

    def size(self, width: int, height: int) -> Self:
        self._set_option("width", width)
        return self._set_option("height", height)

    def png_thumbnail(self, value: bytes) -> Self:
        return self._set_option("png_thumbnail", value)


class StickerAudioMessage(_MessageBuilder):
    _kind = "sticker_audio"

    def __init__(
        self,
        sticker: MediaInput,
        audio: MediaInput,
        seconds: int,
        waveform: bytes,
        **options: Any,
    ) -> None:
        super().__init__(
            {
                "sticker": sticker,
                "audio": audio,
                "seconds": seconds,
                "waveform": waveform,
            },
            options,
        )

    def is_animated(self, enabled: bool = True) -> Self:
        return self._field("is_animated", enabled)

    def size(self, width: int, height: int) -> Self:
        self._field("width", width)
        return self._field("height", height)


class LocationMessage(_MessageBuilder):
    _kind = "location"

    def __init__(self, latitude: float, longitude: float, **options: Any) -> None:
        super().__init__({"latitude": latitude, "longitude": longitude}, options)

    def name(self, value: str) -> Self:
        return self._field("name", value)

    def address(self, value: str) -> Self:
        return self._field("address", value)

    def comment(self, value: str) -> Self:
        return self._field("comment", value)


class ContactMessage(_MessageBuilder):
    _kind = "contact"

    def __init__(self, display_name: str, vcard: str, **options: Any) -> None:
        super().__init__({"display_name": display_name, "vcard": vcard}, options)


class ContactsMessage(_MessageBuilder):
    _kind = "contacts"

    def __init__(
        self,
        contacts: Iterable[tuple[str, str]] = (),
        **options: Any,
    ) -> None:
        super().__init__(list(contacts), options)

    def contact(self, display_name: str, vcard: str) -> Self:
        return self._append_to_content((display_name, vcard))

    def _append_to_content(self, value: tuple[str, str]) -> Self:
        self._content.append(value)
        return self

    def display_name(self, value: str) -> Self:
        return self._set_option("display_name", value)


class ReactionMessage(_MessageBuilder):
    _kind = "reaction"

    def __init__(self, key: WAMessageKey, text: str, **options: Any) -> None:
        super().__init__({"key": key, "text": text}, options)

    def text(self, value: str) -> Self:
        return self._field("text", value)


class EditMessage(_MessageBuilder):
    _kind = "edit"

    def __init__(self, key: WAMessageKey, text: str, **options: Any) -> None:
        super().__init__({"key": key, "text": text}, options)

    def text(self, value: str) -> Self:
        return self._field("text", value)


class DeleteMessage(_MessageBuilder):
    _kind = "delete"

    def __init__(self, key: WAMessageKey, **options: Any) -> None:
        super().__init__(key, options)


class PinMessage(_MessageBuilder):
    _kind = "pin"

    def __init__(
        self,
        key: WAMessageKey,
        type: int = 1,
        time: int | None = None,
        **options: Any,
    ) -> None:
        content: dict[str, Any] = {"key": key, "type": type}
        if time is not None:
            content["time"] = time
        super().__init__(content, options)

    def time(self, value: int) -> Self:
        return self._field("time", value)


class PollMessage(_MessageBuilder):
    _kind = "poll"

    def __init__(
        self,
        name: str,
        options: Iterable[str] = (),
        selectable_count: int | None = None,
        **send_options: Any,
    ) -> None:
        content: dict[str, Any] = {"name": name, "options": list(options)}
        if selectable_count is not None:
            content["selectable_count"] = selectable_count
        super().__init__(content, send_options)

    def option(self, value: str) -> Self:
        return self._append("options", value)

    def selectable_count(self, value: int) -> Self:
        return self._field("selectable_count", value)


class EventMessage(_MessageBuilder):
    _kind = "event"

    def __init__(self, name: str, start_time: int, **options: Any) -> None:
        super().__init__({"name": name, "start_time": start_time}, options)

    def description(self, value: str) -> Self:
        return self._field("description", value)

    def canceled(self, enabled: bool = True) -> Self:
        return self._field("is_canceled", enabled)

    def end_time(self, value: int) -> Self:
        return self._field("end_time", value)

    def location(
        self,
        latitude: float,
        longitude: float,
        *,
        name: str | None = None,
        address: str | None = None,
    ) -> Self:
        value: dict[str, str | float] = {"latitude": latitude, "longitude": longitude}
        if name is not None:
            value["name"] = name
        if address is not None:
            value["address"] = address
        return self._field("location", value)

    def join_link(self, value: str) -> Self:
        return self._field("join_link", value)

    def extra_guests_allowed(self, enabled: bool = True) -> Self:
        return self._field("extra_guests_allowed", enabled)

    def schedule_call(self, enabled: bool = True) -> Self:
        return self._field("is_schedule_call", enabled)

    def reminder(self, offset_sec: int) -> Self:
        self._field("has_reminder", True)
        return self._field("reminder_offset_sec", offset_sec)


class EventInviteMessage(_MessageBuilder):
    _kind = "event_invite"

    def __init__(
        self,
        event_id: str,
        event_title: str,
        start_time: int,
        **options: Any,
    ) -> None:
        super().__init__(
            {"event_id": event_id, "event_title": event_title, "start_time": start_time},
            options,
        )

    def caption(self, value: str) -> Self:
        return self._field("caption", value)

    def jpeg_thumbnail(self, value: bytes) -> Self:
        return self._field("jpeg_thumbnail", value)

    def canceled(self, enabled: bool = True) -> Self:
        return self._field("is_canceled", enabled)

    def end_time(self, value: int) -> Self:
        return self._field("end_time", value)

    def call_link(self, value: str) -> Self:
        return self._field("call_link", value)

    def cover_image_handle(self, value: str) -> Self:
        return self._field("cover_image_handle", value)

    def location_name(self, value: str) -> Self:
        return self._field("location_name", value)

    def last_updated_ts_usec(self, value: int) -> Self:
        return self._field("last_updated_ts_usec", value)

    def status(self, value: int) -> Self:
        return self._field("status", value)


class ProductMessage(_MessageBuilder):
    _kind = "product"

    def __init__(
        self,
        product_id: str,
        title: str,
        currency_code: str,
        price_amount1000: int,
        product_image: MediaInput,
        business_owner_jid: str,
        **options: Any,
    ) -> None:
        super().__init__(
            {
                "product": {
                    "product_id": product_id,
                    "title": title,
                    "currency_code": currency_code,
                    "price_amount1000": price_amount1000,
                    "product_image": product_image,
                },
                "business_owner_jid": business_owner_jid,
            },
            options,
        )

    def product_field(self, key: str, value: Any) -> Self:
        self._content["product"][key] = value
        return self

    def catalog(self, value: Mapping[str, str]) -> Self:
        return self._field("catalog", dict(value))

    def body(self, value: str) -> Self:
        return self._field("body", value)

    def footer(self, value: str) -> Self:
        return self._field("footer", value)


class ButtonMessage(_MessageBuilder):
    _kind = "buttons"

    def __init__(
        self,
        text: str = "",
        buttons: Iterable[Mapping[str, str]] = (),
        **options: Any,
    ) -> None:
        super().__init__({"text": text, "buttons": [dict(button) for button in buttons]}, options)

    def text(self, value: str) -> Self:
        return self._field("text", value)

    def header(self, value: str) -> Self:
        return self._field("header", value)

    def footer(self, value: str) -> Self:
        return self._field("footer", value)

    def button(self, text: str, id: str) -> Self:
        return self._append("buttons", {"text": text, "id": id})


class ListMessage(_MessageBuilder):
    _kind = "list"

    def __init__(
        self,
        description: str = "",
        button_text: str = "",
        sections: Iterable[Mapping[str, Any]] = (),
        **options: Any,
    ) -> None:
        super().__init__(
            {
                "description": description,
                "button_text": button_text,
                "sections": [dict(section) for section in sections],
            },
            options,
        )

    def description(self, value: str) -> Self:
        return self._field("description", value)

    def button_text(self, value: str) -> Self:
        return self._field("button_text", value)

    def title(self, value: str) -> Self:
        return self._field("title", value)

    def footer(self, value: str) -> Self:
        return self._field("footer", value)

    def section(self, title: str, rows: Iterable[Mapping[str, Any]]) -> Self:
        return self._append("sections", {"title": title, "rows": [dict(row) for row in rows]})


class NativeFlowMessage(_MessageBuilder):
    _kind = "native_flow"

    def __init__(
        self,
        text: str = "",
        buttons: Iterable[Mapping[str, Any]] = (),
        **options: Any,
    ) -> None:
        super().__init__({"text": text, "buttons": [dict(button) for button in buttons]}, options)

    def text(self, value: str) -> Self:
        return self._field("text", value)

    def header(self, value: str) -> Self:
        return self._field("header", value)

    def footer(self, value: str) -> Self:
        return self._field("footer", value)

    def button(self, name: str, params: Mapping[str, Any]) -> Self:
        return self._append("buttons", {"name": name, "params": dict(params)})


class TemplateButtonsMessage(_MessageBuilder):
    _kind = "template_buttons"

    def __init__(
        self,
        text: str = "",
        buttons: Iterable[Mapping[str, str]] = (),
        **options: Any,
    ) -> None:
        super().__init__({"text": text, "buttons": [dict(button) for button in buttons]}, options)

    def text(self, value: str) -> Self:
        return self._field("text", value)

    def title(self, value: str) -> Self:
        return self._field("title", value)

    def footer(self, value: str) -> Self:
        return self._field("footer", value)

    def reply(self, text: str, id: str) -> Self:
        return self._append("buttons", {"type": "reply", "text": text, "id": id})

    def url(self, text: str, url: str) -> Self:
        return self._append("buttons", {"type": "url", "text": text, "url": url})

    def call(self, text: str, phone_number: str) -> Self:
        return self._append("buttons", {"type": "call", "text": text, "phone_number": phone_number})


class InteractiveMessage(_MessageBuilder):
    _kind = "interactive"

    def __init__(self, interactive: Mapping[str, Any], **options: Any) -> None:
        super().__init__(dict(interactive), options)


class CarouselMessage(_MessageBuilder):
    _kind = "carousel"

    def __init__(
        self,
        body: str = "",
        cards: Iterable[Mapping[str, Any]] = (),
        **options: Any,
    ) -> None:
        super().__init__({"body": body, "cards": [dict(card) for card in cards]}, options)

    def body(self, value: str) -> Self:
        return self._field("body", value)

    def footer(self, value: str) -> Self:
        return self._field("footer", value)

    def card(self, value: Mapping[str, Any]) -> Self:
        return self._append("cards", dict(value))


class RichHtmlMessage(_MessageBuilder):
    """Experimental internal Rich Response HTML; may not work on some devices or WhatsApp versions."""

    _kind = "rich_html"

    def __init__(self, html: str, **options: Any) -> None:
        super().__init__({"html": html}, options)

    def title(self, value: str) -> Self:
        return self._field("title", value)

    def trusted_sources(self, *sources: str) -> Self:
        return self._field("trusted_sources", list(sources))

    def force_forwarded(self, enabled: bool = True) -> Self:
        return self._field("force_forwarded", enabled)


class RichResponseMessage(_MessageBuilder):
    """Experimental internal Rich Response; may not work on some devices or WhatsApp versions."""

    _kind = "rich_response"

    def __init__(
        self,
        sections: Iterable[Mapping[str, Any]] = (),
        **options: Any,
    ) -> None:
        super().__init__({"sections": [dict(section) for section in sections]}, options)

    def section(self, value: Mapping[str, Any]) -> Self:
        return self._append("sections", dict(value))

    def title(self, value: str) -> Self:
        return self._field("title", value)

    def submessage(self, value: Mapping[str, Any]) -> Self:
        self._content.setdefault("submessages", []).append(dict(value))
        return self

    def force_forwarded(self, enabled: bool = True) -> Self:
        return self._field("force_forwarded", enabled)


class RawMessage(_MessageBuilder):
    _kind = "raw_message"

    def __init__(self, message: Any, **options: Any) -> None:
        super().__init__(message, options)


class MessageBuilder:
    """Static helpers that return payloads ready for ``send_message()``."""

    @staticmethod
    def text(text: str, **options: Any) -> MessageContent:
        return TextMessage(text, **options).build()

    @staticmethod
    def image(image: MediaInput, **options: Any) -> MessageContent:
        return ImageMessage(image, **options).build()

    @staticmethod
    def audio(audio: MediaInput, **options: Any) -> MessageContent:
        return AudioMessage(audio, **options).build()

    @staticmethod
    def voice_note(audio: MediaInput, **options: Any) -> MessageContent:
        return VoiceNoteMessage(audio, **options).build()

    @staticmethod
    def video(video: MediaInput, **options: Any) -> MessageContent:
        return VideoMessage(video, **options).build()

    @staticmethod
    def document(document: MediaInput, **options: Any) -> MessageContent:
        return DocumentMessage(document, **options).build()

    @staticmethod
    def sticker(sticker: MediaInput, **options: Any) -> MessageContent:
        return StickerMessage(sticker, **options).build()

    @staticmethod
    def sticker_audio(
        sticker: MediaInput,
        audio: MediaInput,
        seconds: int,
        waveform: bytes,
        *,
        is_animated: bool | None = None,
        width: int | None = None,
        height: int | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = StickerAudioMessage(sticker, audio, seconds, waveform, **options)
        if is_animated is not None:
            builder.is_animated(is_animated)
        if width is not None:
            builder._field("width", width)
        if height is not None:
            builder._field("height", height)
        return builder.build()

    @staticmethod
    def location(
        latitude: float,
        longitude: float,
        *,
        name: str | None = None,
        address: str | None = None,
        comment: str | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = LocationMessage(latitude, longitude, **options)
        if name is not None:
            builder.name(name)
        if address is not None:
            builder.address(address)
        if comment is not None:
            builder.comment(comment)
        return builder.build()

    @staticmethod
    def contact(display_name: str, vcard: str, **options: Any) -> MessageContent:
        return ContactMessage(display_name, vcard, **options).build()

    @staticmethod
    def contacts(
        contacts: Iterable[tuple[str, str]],
        *,
        display_name: str | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = ContactsMessage(contacts, **options)
        if display_name is not None:
            builder.display_name(display_name)
        return builder.build()

    @staticmethod
    def reaction(key: WAMessageKey, text: str, **options: Any) -> MessageContent:
        return ReactionMessage(key, text, **options).build()

    @staticmethod
    def edit(key: WAMessageKey, text: str, **options: Any) -> MessageContent:
        return EditMessage(key, text, **options).build()

    @staticmethod
    def delete(key: WAMessageKey, **options: Any) -> MessageContent:
        return DeleteMessage(key, **options).build()

    @staticmethod
    def pin(
        key: WAMessageKey,
        type: int = 1,
        time: int | None = None,
        **options: Any,
    ) -> MessageContent:
        return PinMessage(key, type=type, time=time, **options).build()

    @staticmethod
    def poll(
        name: str,
        options: Iterable[str],
        *,
        selectable_count: int | None = None,
        **send_options: Any,
    ) -> MessageContent:
        return PollMessage(
            name,
            options,
            selectable_count=selectable_count,
            **send_options,
        ).build()

    @staticmethod
    def event(
        name: str,
        start_time: int,
        *,
        description: str | None = None,
        is_canceled: bool | None = None,
        end_time: int | None = None,
        location: Mapping[str, str | float] | None = None,
        join_link: str | None = None,
        extra_guests_allowed: bool | None = None,
        is_schedule_call: bool | None = None,
        has_reminder: bool | None = None,
        reminder_offset_sec: int | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = EventMessage(name, start_time, **options)
        content = {
            "description": description,
            "is_canceled": is_canceled,
            "end_time": end_time,
            "location": dict(location) if location is not None else None,
            "join_link": join_link,
            "extra_guests_allowed": extra_guests_allowed,
            "is_schedule_call": is_schedule_call,
            "has_reminder": has_reminder,
            "reminder_offset_sec": reminder_offset_sec,
        }
        for key, value in content.items():
            if value is not None:
                builder._field(key, value)
        return builder.build()

    @staticmethod
    def event_invite(
        event_id: str,
        event_title: str,
        start_time: int,
        *,
        caption: str | None = None,
        jpeg_thumbnail: bytes | None = None,
        is_canceled: bool | None = None,
        end_time: int | None = None,
        call_link: str | None = None,
        cover_image_handle: str | None = None,
        location_name: str | None = None,
        last_updated_ts_usec: int | None = None,
        status: int | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = EventInviteMessage(event_id, event_title, start_time, **options)
        content = {
            "caption": caption,
            "jpeg_thumbnail": jpeg_thumbnail,
            "is_canceled": is_canceled,
            "end_time": end_time,
            "call_link": call_link,
            "cover_image_handle": cover_image_handle,
            "location_name": location_name,
            "last_updated_ts_usec": last_updated_ts_usec,
            "status": status,
        }
        for key, value in content.items():
            if value is not None:
                builder._field(key, value)
        return builder.build()

    @staticmethod
    def product(
        product_id: str,
        title: str,
        currency_code: str,
        price_amount1000: int,
        product_image: MediaInput,
        business_owner_jid: str,
        *,
        description: str | None = None,
        retailer_id: str | None = None,
        url: str | None = None,
        product_image_count: int | None = None,
        first_image_id: str | None = None,
        catalog: Mapping[str, str] | None = None,
        body: str | None = None,
        footer: str | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = ProductMessage(
            product_id,
            title,
            currency_code,
            price_amount1000,
            product_image,
            business_owner_jid,
            **options,
        )
        product_fields = {
            "description": description,
            "retailer_id": retailer_id,
            "url": url,
            "product_image_count": product_image_count,
            "first_image_id": first_image_id,
        }
        for key, value in product_fields.items():
            if value is not None:
                builder.product_field(key, value)
        if catalog is not None:
            builder.catalog(catalog)
        if body is not None:
            builder.body(body)
        if footer is not None:
            builder.footer(footer)
        return builder.build()

    @staticmethod
    def buttons(
        text: str,
        buttons: Iterable[Mapping[str, str]],
        *,
        header: str | None = None,
        footer: str | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = ButtonMessage(text, buttons, **options)
        if header is not None:
            builder.header(header)
        if footer is not None:
            builder.footer(footer)
        return builder.build()

    @staticmethod
    def list(
        description: str,
        button_text: str,
        sections: Iterable[Mapping[str, Any]],
        *,
        title: str | None = None,
        footer: str | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = ListMessage(description, button_text, sections, **options)
        if title is not None:
            builder.title(title)
        if footer is not None:
            builder.footer(footer)
        return builder.build()

    @staticmethod
    def native_flow(
        text: str,
        buttons: Iterable[Mapping[str, Any]],
        *,
        header: str | None = None,
        footer: str | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = NativeFlowMessage(text, buttons, **options)
        if header is not None:
            builder.header(header)
        if footer is not None:
            builder.footer(footer)
        return builder.build()

    @staticmethod
    def template_buttons(
        text: str,
        buttons: Iterable[Mapping[str, str]],
        *,
        title: str | None = None,
        footer: str | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = TemplateButtonsMessage(text, buttons, **options)
        if title is not None:
            builder.title(title)
        if footer is not None:
            builder.footer(footer)
        return builder.build()

    @staticmethod
    def interactive(interactive: Mapping[str, Any], **options: Any) -> MessageContent:
        return InteractiveMessage(interactive, **options).build()

    @staticmethod
    def carousel(
        body: str,
        cards: Iterable[Mapping[str, Any]],
        *,
        footer: str | None = None,
        **options: Any,
    ) -> MessageContent:
        builder = CarouselMessage(body, cards, **options)
        if footer is not None:
            builder.footer(footer)
        return builder.build()

    @staticmethod
    def rich_html(
        html: str,
        *,
        title: str | None = None,
        trusted_sources: Iterable[str] | None = None,
        force_forwarded: bool = False,
        **options: Any,
    ) -> MessageContent:
        """Experimental internal Rich Response HTML; may not work on some devices or WhatsApp versions."""
        builder = RichHtmlMessage(html, **options)
        if title is not None:
            builder.title(title)
        if trusted_sources is not None:
            builder.trusted_sources(*trusted_sources)
        if force_forwarded:
            builder.force_forwarded()
        return builder.build()

    @staticmethod
    def rich_response(
        sections: Iterable[Mapping[str, Any]],
        *,
        title: str | None = None,
        submessages: Iterable[Mapping[str, Any]] | None = None,
        force_forwarded: bool = False,
        **options: Any,
    ) -> MessageContent:
        """Experimental internal Rich Response; may not work on some devices or WhatsApp versions."""
        builder = RichResponseMessage(sections, **options)
        if title is not None:
            builder.title(title)
        for submessage in submessages or ():
            builder.submessage(submessage)
        if force_forwarded:
            builder.force_forwarded()
        return builder.build()

    @staticmethod
    def raw_message(message: Any, **options: Any) -> MessageContent:
        return RawMessage(message, **options).build()


__all__ = [
    "AudioMessage",
    "ButtonMessage",
    "CarouselMessage",
    "ContactMessage",
    "ContactsMessage",
    "DeleteMessage",
    "DocumentMessage",
    "EditMessage",
    "EventInviteMessage",
    "EventMessage",
    "ImageMessage",
    "InteractiveMessage",
    "ListMessage",
    "LocationMessage",
    "MessageBuilder",
    "NativeFlowMessage",
    "PinMessage",
    "PollMessage",
    "ProductMessage",
    "RawMessage",
    "ReactionMessage",
    "RichHtmlMessage",
    "RichResponseMessage",
    "StickerAudioMessage",
    "StickerMessage",
    "TemplateButtonsMessage",
    "TextMessage",
    "VideoMessage",
    "VoiceNoteMessage",
]
