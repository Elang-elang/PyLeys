"""Public payload types for the PyLeys client API."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Literal,
    NotRequired,
    Required,
    TypedDict,
    TypeVar,
)

from google.protobuf.message import Message as ProtoMessage

from ..exceptions import MediaRetryError
from ..messages import QuotedMessage, WAMessage, WAMessageKey
from ..wabinary.types import BinaryNode

if TYPE_CHECKING:
    from ..proto.WAProto_pb2 import Message as WAProtoMessage
else:
    WAProtoMessage = ProtoMessage

EventPayload = TypeVar("EventPayload", contravariant=True)
EventHandler = Callable[[EventPayload], Awaitable[None] | None]
MediaInput = bytes | bytearray | memoryview | Path | str

EventName = Literal[
    "connection.update",
    "creds.update",
    "messaging-history.set",
    "messaging-history.status",
    "chats.upsert",
    "chats.update",
    "lid-mapping.update",
    "chats.delete",
    "presence.update",
    "contacts.upsert",
    "contacts.update",
    "messages.delete",
    "messages.update",
    "messages.media-update",
    "messages.upsert",
    "messages.reaction",
    "message-receipt.update",
    "groups.upsert",
    "groups.update",
    "group-participants.update",
    "group.join-request",
    "group.member-tag.update",
    "blocklist.set",
    "blocklist.update",
    "call",
    "labels.edit",
    "labels.association",
    "newsletter.reaction",
    "newsletter.view",
    "newsletter-participants.update",
    "newsletter-settings.update",
    "message-capping.update",
    "chats.lock",
    "settings.update",
    "error",
    "error.process",
    "error.messages",
    "error.messages.upsert",
    "error.messages.update",
    "error.messages.delete",
    "error.messages.reaction",
    "error.messages.media-update",
    "error.groups",
    "error.groups.update",
    "error.groups.upsert",
    "error.group-participants",
    "error.group-participants.update",
    "error.call",
    "error.blocklist",
    "error.blocklist.update",
    "error.contacts",
    "error.contacts.update",
    "error.chats",
    "error.chats.update",
    "error.messaging-history",
    "error.messaging-history.set",
    "error.newsletter",
    "error.newsletter.reaction",
    "error.connection",
    "error.connection.update",
    "error.creds",
    "error.creds.update",
]


@dataclass(frozen=True, slots=True)
class EventError:
    """An exception raised while handling or processing an emitted event."""

    listener: str
    value: object
    error: Exception


class DecryptedMessage(TypedDict):
    """Payload emitted by ``message.decrypted``."""

    id: str
    chat_jid: str
    sender_jid: str | None
    timestamp_s: int
    text: str | None
    message: WAProtoMessage
    quoted_message: QuotedMessage | None


class MediaRetryData(TypedDict):
    ciphertext: bytes
    iv: bytes


class MediaUpdate(TypedDict):
    """One ``messages.media-update`` result from WhatsApp."""

    key: WAMessageKey
    media: NotRequired[MediaRetryData]
    error: NotRequired[MediaRetryError]


class SendOptions(TypedDict, total=False):
    """Send controls and media fields; valid fields depend on message type."""

    quoted: WAMessage | QuotedMessage | WAMessageKey
    fanout: bool
    include_phash: bool
    wait_ack: bool
    timeout_s: float
    upload_timeout_s: float
    caption: str
    mimetype: str
    seconds: int
    ptt: bool
    waveform: bytes
    gif_playback: bool
    width: int
    height: int
    jpeg_thumbnail: bytes
    filename: str
    title: str
    page_count: int
    is_animated: bool
    png_thumbnail: bytes
    latitude: float
    longitude: float
    name: str
    address: str
    comment: str
    display_name: str
    vcard: str
    mentions: list[str]
    mention_all: bool
    view_once: bool
    status_jid_list: list[str]
    association: MessageAssociationSpec


class MessageAssociationSpec(TypedDict):
    """WhatsApp message association metadata (for example album or HD upload)."""

    type: str
    parent: WAMessage | QuotedMessage | WAMessageKey
    message_index: NotRequired[int]


class RelayOptions(TypedDict, total=False):
    quoted: WAMessage | QuotedMessage | WAMessageKey
    fanout: bool
    include_phash: bool
    wait_ack: bool
    timeout_s: float
    mentions: list[str]
    view_once: bool
    status_jid_list: list[str]
    additional_nodes: list[BinaryNode]
    association: MessageAssociationSpec


class SendPayloadOptions(SendOptions, total=False):
    pass


class TextContent(SendPayloadOptions):
    text: Required[str]


class ImageContent(SendPayloadOptions):
    image: Required[MediaInput]


class AudioContent(SendPayloadOptions):
    audio: Required[MediaInput]


class VoiceNoteContent(SendPayloadOptions):
    voice_note: Required[MediaInput]


class VideoContent(SendPayloadOptions):
    video: Required[MediaInput]


class DocumentContent(SendPayloadOptions):
    document: Required[MediaInput]


class StickerContent(SendPayloadOptions):
    sticker: Required[MediaInput]
    mimetype: NotRequired[str]
    is_animated: NotRequired[bool]
    is_lottie: NotRequired[bool]
    accessibility_label: NotRequired[str]
    creator: NotRequired[str]
    name_pack: NotRequired[str]
    ai_creator: NotRequired[bool]
    emojis: NotRequired[list[str]]
    pack_id: NotRequired[str]
    audio: NotRequired[MediaInput]
    seconds: NotRequired[int]
    waveform: NotRequired[bytes]
    width: NotRequired[int]
    height: NotRequired[int]
    png_thumbnail: NotRequired[bytes]


class LocationContent(SendPayloadOptions):
    location: Required[dict[str, str | float]]


class ContactContent(SendPayloadOptions):
    contact: Required[dict[str, str]]


class ContactsContent(SendPayloadOptions):
    contacts: Required[list[tuple[str, str]]]


class ReactionSpec(TypedDict):
    key: WAMessageKey
    text: str


class ReactionContent(SendPayloadOptions):
    reaction: Required[ReactionSpec]


class EditSpec(TypedDict):
    key: WAMessageKey
    text: str


class EditContent(SendPayloadOptions):
    edit: Required[EditSpec]


class DeleteContent(SendPayloadOptions):
    delete: Required[WAMessageKey]


class PinContent(SendPayloadOptions):
    pin: Required[WAMessageKey]
    type: Required[Literal[1, 2]]
    time: NotRequired[Literal[86400, 604800, 2592000]]


class PollSpec(TypedDict):
    name: str
    options: list[str]
    selectable_count: NotRequired[int]


class PollContent(SendPayloadOptions):
    poll: Required[PollSpec]


class EventSpec(TypedDict):
    name: str
    start_time: int
    description: NotRequired[str]
    is_canceled: NotRequired[bool]
    end_time: NotRequired[int]
    location: NotRequired[dict[str, str | float]]
    join_link: NotRequired[str]
    extra_guests_allowed: NotRequired[bool]
    is_schedule_call: NotRequired[bool]
    has_reminder: NotRequired[bool]
    reminder_offset_sec: NotRequired[int]


class EventContent(SendPayloadOptions):
    event: Required[EventSpec]


class EventInviteSpec(TypedDict):
    event_id: str
    event_title: str
    start_time: int
    caption: NotRequired[str]
    jpeg_thumbnail: NotRequired[bytes]
    is_canceled: NotRequired[bool]
    end_time: NotRequired[int]
    call_link: NotRequired[str]
    cover_image_handle: NotRequired[str]
    location_name: NotRequired[str]
    last_updated_ts_usec: NotRequired[int]
    status: NotRequired[int]


class EventInviteContent(SendPayloadOptions):
    event_invite: Required[EventInviteSpec]


class ProductSnapshotSpec(TypedDict):
    product_id: str
    title: str
    currency_code: str
    price_amount1000: int
    product_image: bytes | Path
    description: NotRequired[str]
    retailer_id: NotRequired[str]
    url: NotRequired[str]
    product_image_count: NotRequired[int]
    first_image_id: NotRequired[str]


class ProductSpec(TypedDict):
    product: ProductSnapshotSpec
    business_owner_jid: str
    catalog: NotRequired[dict[str, str]]
    body: NotRequired[str]
    footer: NotRequired[str]


class ProductContent(SendPayloadOptions):
    product: Required[ProductSpec]


class ButtonSpec(TypedDict):
    text: str
    id: str


class ButtonsSpec(TypedDict):
    text: str
    buttons: list[ButtonSpec]
    header: NotRequired[str]
    footer: NotRequired[str]


class ListRowSpec(TypedDict):
    title: str
    row_id: str
    description: NotRequired[str]


class ListSectionSpec(TypedDict):
    title: str
    rows: list[ListRowSpec]


class ListSpec(TypedDict):
    description: str
    button_text: str
    sections: list[ListSectionSpec]
    title: NotRequired[str]
    footer: NotRequired[str]


class NativeFlowButtonSpec(TypedDict):
    name: str
    params: dict[str, object]


class NativeFlowSpec(TypedDict):
    text: str
    buttons: list[NativeFlowButtonSpec]
    header: NotRequired[str]
    footer: NotRequired[str]


class TemplateButtonSpec(TypedDict):
    type: Literal["reply", "url", "call"]
    text: str
    id: NotRequired[str]
    url: NotRequired[str]
    phone_number: NotRequired[str]


class TemplateButtonsSpec(TypedDict):
    text: str
    buttons: list[TemplateButtonSpec]
    title: NotRequired[str]
    footer: NotRequired[str]


class RichHtmlSpec(TypedDict):
    html: str
    title: NotRequired[str]
    trusted_sources: NotRequired[list[str]]
    force_forwarded: NotRequired[bool]


class RichResponseSpec(TypedDict):
    sections: list[dict[str, object]]
    title: NotRequired[str]
    submessages: NotRequired[list[dict[str, object]]]
    force_forwarded: NotRequired[bool]


class ButtonsContent(SendPayloadOptions):
    buttons: Required[ButtonsSpec]


class ListContent(SendPayloadOptions):
    list: Required[ListSpec]


class NativeFlowContent(SendPayloadOptions):
    native_flow: Required[NativeFlowSpec]


class TemplateButtonsContent(SendPayloadOptions):
    template_buttons: Required[TemplateButtonsSpec]


class InteractiveContent(SendPayloadOptions):
    interactive: Required[dict[str, object]]


class CarouselSpec(TypedDict):
    body: str
    cards: list[dict[str, object]]
    footer: NotRequired[str]


class CarouselContent(SendPayloadOptions):
    carousel: Required[CarouselSpec]


class RichHtmlContent(SendPayloadOptions):
    rich_html: Required[RichHtmlSpec]


class RichResponseContent(SendPayloadOptions):
    rich_response: Required[RichResponseSpec]


class RawMessageContent(SendPayloadOptions):
    raw_message: Required[WAProtoMessage]


class AlbumSpec(TypedDict):
    expected_image_count: NotRequired[int]
    expected_video_count: NotRequired[int]


class AlbumContent(SendPayloadOptions):
    album: Required[AlbumSpec]


class ForwardContent(SendPayloadOptions):
    forward: Required[WAMessage]


class GroupInviteSpec(TypedDict):
    invite_code: str
    invite_expiration: int
    text: str
    jid: str
    subject: str


class GroupInviteContent(SendPayloadOptions):
    group_invite: Required[GroupInviteSpec]


class ButtonReplySpec(TypedDict):
    display_text: str
    id: str
    index: int


class ButtonReplyContent(SendPayloadOptions):
    button_reply: Required[ButtonReplySpec]
    type: Required[Literal["template", "plain"]]


class ListReplyContent(SendPayloadOptions):
    list_reply: Required[dict[str, object]]


class SharePhoneNumberContent(SendPayloadOptions):
    share_phone_number: Required[bool]


class RequestPhoneNumberContent(SendPayloadOptions):
    request_phone_number: Required[bool]


class LimitSharingContent(SendPayloadOptions):
    limit_sharing: Required[bool]


class DisappearingMessagesContent(SendPayloadOptions):
    disappearing_messages_in_chat: Required[bool | int]


MessageContent = (
    TextContent
    | ImageContent
    | AudioContent
    | VoiceNoteContent
    | VideoContent
    | DocumentContent
    | StickerContent
    | AlbumContent
    | ForwardContent
    | GroupInviteContent
    | ButtonReplyContent
    | ListReplyContent
    | SharePhoneNumberContent
    | RequestPhoneNumberContent
    | LimitSharingContent
    | DisappearingMessagesContent
    | LocationContent
    | ContactContent
    | ContactsContent
    | ReactionContent
    | EditContent
    | DeleteContent
    | PinContent
    | PollContent
    | EventContent
    | EventInviteContent
    | ProductContent
    | ButtonsContent
    | ListContent
    | NativeFlowContent
    | TemplateButtonsContent
    | InteractiveContent
    | CarouselContent
    | RichHtmlContent
    | RichResponseContent
    | RawMessageContent
)
