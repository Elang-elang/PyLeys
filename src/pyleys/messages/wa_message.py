from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import TYPE_CHECKING, Any, Literal

from google.protobuf.message import Message as ProtoMessage

from ..defaults import STATUS_JID
from ..wabinary.jid import jid_normalized_user

if TYPE_CHECKING:
    from ..proto.WAProto_pb2 import Message as WAProtoMessage
else:
    WAProtoMessage = ProtoMessage


@dataclass(frozen=True, slots=True)
class WAMessageKey:
    """Message identity used for replies, edits, deletes, reactions, and receipts.

    ``remote_jid`` is the chat JID; ``participant`` is set for group and
    broadcast Status messages.
    ``from_me`` indicates whether the connected account sent the message.
    """

    remote_jid: str
    id: str
    from_me: bool
    participant: str | None = None
    server_id: str | None = dataclass_field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class WAMessage:
    """Decrypted WhatsApp message and its transport metadata.

    ``message`` is a generated WAProto ``Message`` protobuf. Text can be read
    with :func:`extract_message_text`; non-text payloads remain available on
    the corresponding protobuf field.
    """

    key: WAMessageKey
    message_timestamp: int
    message: WAProtoMessage
    push_name: str | None = None
    quoted_message: QuotedMessage | None = None

    @property
    def is_status(self) -> bool:
        """Whether this message is a WhatsApp Status/Story update."""
        return self.key.remote_jid == STATUS_JID


@dataclass(frozen=True, slots=True)
class MessageUpsert:
    """A batch emitted by ``messages.upsert``.

    ``type`` is ``"notify"`` for a live message and ``"append"`` for an
    offline/history message batch.
    """

    messages: list[WAMessage]
    type: Literal["notify", "append"]


@dataclass(frozen=True, slots=True)
class QuotedMessage:
    """A message quoted/replied to by another message."""

    key: WAMessageKey
    message: WAProtoMessage
    text: str | None = None


def encode_wa_message_bytes(payload: bytes) -> bytes:
    """
    Apply WhatsApp Web's random PKCS7-like padding (1..16 bytes).

    Baileys calls this `writeRandomPadMax16`. It is applied *before* Signal encryption.
    """

    if not isinstance(payload, (bytes, bytearray, memoryview)):
        raise TypeError("payload must be bytes-like")
    pad_len = (secrets.token_bytes(1)[0] & 0x0F) + 1
    return bytes(payload) + bytes([pad_len]) * pad_len


def decode_wa_message_bytes(padded: bytes) -> bytes:
    """
    Remove WhatsApp Web's random padding applied by `encode_wa_message_bytes`.

    Baileys calls this `unpadRandomMax16`.
    """

    if not isinstance(padded, (bytes, bytearray, memoryview)):
        raise TypeError("padded must be bytes-like")
    b = bytes(padded)
    if not b:
        raise ValueError("cannot unpad empty bytes")
    pad_len = b[-1]
    if pad_len <= 0 or pad_len > len(b):
        raise ValueError("invalid pad length")
    # All pad bytes should equal pad_len, but be permissive for forward-compat.
    return b[:-pad_len]


def normalize_message_content(msg: Any) -> Any:
    """Unwrap standard WhatsApp future-proof message wrappers."""
    has_field = getattr(msg, "HasField", None)
    if not callable(has_field):
        return msg
    for _ in range(5):
        wrapper = next(
            (
                getattr(msg, name)
                for name in (
                    "ephemeralMessage",
                    "viewOnceMessage",
                    "documentWithCaptionMessage",
                    "viewOnceMessageV2",
                    "viewOnceMessageV2Extension",
                )
                if has_field(name)
            ),
            None,
        )
        if wrapper is None or not wrapper.HasField("message"):
            break
        msg = wrapper.message
        has_field = msg.HasField
    return msg


def _find_context_info(msg: Any) -> Any | None:
    msg = normalize_message_content(msg)
    has_field = getattr(msg, "HasField", None)
    descriptor = getattr(msg, "DESCRIPTOR", None)
    if not callable(has_field) or descriptor is None:
        return None
    for field in descriptor.fields:
        if field.message_type is None or field.name in ("contextInfo", "messageContextInfo"):
            continue
        try:
            if not has_field(field.name):
                continue
        except ValueError:
            continue
        inner = getattr(msg, field.name)
        inner_descriptor = getattr(inner, "DESCRIPTOR", None)
        if inner_descriptor is None or "contextInfo" not in inner_descriptor.fields_by_name:
            continue
        if inner.HasField("contextInfo"):
            return inner.contextInfo
    return None


def extract_quoted_message(
    msg: Any,
    *,
    chat_jid: str = "",
    own_jids: set[str] | None = None,
) -> QuotedMessage | None:
    """Return the message quoted by ``msg``, including its key and extracted text."""
    context = _find_context_info(msg)
    if context is None or not context.HasField("quotedMessage"):
        return None

    participant = context.participant or None
    own_normalized = {
        normalized for jid in (own_jids or set()) if (normalized := jid_normalized_user(jid))
    }
    participant_normalized = jid_normalized_user(participant) if participant else ""
    quoted = context.quotedMessage
    return QuotedMessage(
        key=WAMessageKey(
            remote_jid=context.remoteJid or chat_jid,
            id=context.stanzaId,
            from_me=bool(participant_normalized and participant_normalized in own_normalized),
            participant=participant,
        ),
        message=quoted,
        text=extract_message_text(quoted),
    )


def extract_message_text(msg: Any) -> str | None:
    """
    Best-effort text extraction from a `proto.Message` (WAProto).

    Returns the most user-visible string if present.

    For non-text messages (images, audio, location), this returns a short
    placeholder or caption so demo apps have something sensible to display.
    """

    if msg is None:
        return None

    msg = normalize_message_content(msg)

    # Plain conversation text
    conv = getattr(msg, "conversation", None)
    if isinstance(conv, str) and conv:
        return conv

    # extendedTextMessage.text
    etm = getattr(msg, "extendedTextMessage", None)
    text = getattr(etm, "text", None) if etm is not None else None
    if isinstance(text, str) and text:
        return text

    has_field = getattr(msg, "HasField", None)
    has_field_fn = has_field if callable(has_field) else None

    # Button, list, and native-flow choices arrive as protocol response messages.
    if has_field_fn is not None:
        if has_field_fn("buttonsResponseMessage"):
            response = msg.buttonsResponseMessage
            return response.selectedDisplayText or response.selectedButtonId or "[button response]"
        if has_field_fn("templateButtonReplyMessage"):
            response = msg.templateButtonReplyMessage
            return response.selectedDisplayText or response.selectedId or "[button response]"
        if has_field_fn("listResponseMessage"):
            response = msg.listResponseMessage
            return response.title or response.singleSelectReply.selectedRowId or "[list response]"
        if has_field_fn("interactiveResponseMessage"):
            response = msg.interactiveResponseMessage
            native = response.nativeFlowResponseMessage
            if native.paramsJson:
                try:
                    parsed = json.loads(native.paramsJson)
                    if isinstance(parsed, dict):
                        return str(
                            parsed.get("id") or parsed.get("selected_id") or native.paramsJson
                        )
                except (TypeError, ValueError):
                    return str(native.paramsJson)
            return str(response.body.text or "[interactive response]")
        if has_field_fn("botForwardedMessage"):
            forwarded = msg.botForwardedMessage
            if forwarded.HasField("message") and forwarded.message.HasField("richResponseMessage"):
                rich = forwarded.message.richResponseMessage
                for part in rich.submessages:
                    if part.messageText:
                        return str(part.messageText)
                return "[rich response]"

    # Documents (caption if any, otherwise a filename/title placeholder).
    if has_field_fn is not None and has_field_fn("documentMessage"):
        dm = msg.documentMessage
        cap = getattr(dm, "caption", None)
        if isinstance(cap, str) and cap:
            return cap
        fn = getattr(dm, "fileName", None)
        title = getattr(dm, "title", None)
        label = title or fn
        if isinstance(label, str) and label:
            return f"[document] {label}"
        return "[document]"

    if has_field_fn is not None:
        if has_field_fn("buttonsMessage"):
            return msg.buttonsMessage.contentText or "[buttons]"
        if has_field_fn("listMessage"):
            return msg.listMessage.description or msg.listMessage.title or "[list]"
        if has_field_fn("interactiveMessage"):
            return msg.interactiveMessage.body.text or "[interactive]"

    # Contacts (vcard).
    if has_field_fn is not None and has_field_fn("contactMessage"):
        cm = msg.contactMessage
        dn = getattr(cm, "displayName", None)
        if isinstance(dn, str) and dn:
            return f"[contact] {dn}"
        return "[contact]"

    # Contacts array.
    if has_field_fn is not None and has_field_fn("contactsArrayMessage"):
        cam = msg.contactsArrayMessage
        dn = getattr(cam, "displayName", None)
        if isinstance(dn, str) and dn:
            return f"[contacts] {dn}"
        contacts = getattr(cam, "contacts", None)
        try:
            n = len(contacts) if contacts is not None else 0
        except Exception:
            n = 0
        return f"[contacts] {n}" if n else "[contacts]"

    # Image caption (if any), otherwise show a placeholder.
    if has_field_fn is not None and has_field_fn("imageMessage"):
        im = msg.imageMessage
        cap = getattr(im, "caption", None)
        if isinstance(cap, str) and cap:
            return cap
        return "[image]"

    # Video caption (if any), otherwise show a placeholder.
    if has_field_fn is not None and has_field_fn("videoMessage"):
        vm = msg.videoMessage
        cap = getattr(vm, "caption", None)
        if isinstance(cap, str) and cap:
            return cap
        gif = getattr(vm, "gifPlayback", None)
        return "[gif]" if gif is True else "[video]"

    # Audio/PTT has no caption; show a placeholder.
    if has_field_fn is not None and has_field_fn("audioMessage"):
        am = msg.audioMessage
        ptt = getattr(am, "ptt", None)
        if ptt is True:
            return "[voice message]"
        return "[audio]"

    # Static location.
    if has_field_fn is not None and has_field_fn("locationMessage"):
        lm = msg.locationMessage
        name = getattr(lm, "name", None)
        address = getattr(lm, "address", None)
        comment = getattr(lm, "comment", None)

        parts: list[str] = []
        if isinstance(name, str) and name:
            parts.append(name)
        if isinstance(address, str) and address:
            parts.append(address)
        if isinstance(comment, str) and comment:
            parts.append(comment)
        if parts:
            return " / ".join(parts)

        lat = getattr(lm, "degreesLatitude", None)
        lng = getattr(lm, "degreesLongitude", None)
        if isinstance(lat, (float, int)) and isinstance(lng, (float, int)):
            return f"[location] {float(lat):.6f},{float(lng):.6f}"
        return "[location]"

    # Live location.
    if has_field_fn is not None and has_field_fn("liveLocationMessage"):
        ll = msg.liveLocationMessage
        cap = getattr(ll, "caption", None)
        if isinstance(cap, str) and cap:
            return cap
        lat = getattr(ll, "degreesLatitude", None)
        lng = getattr(ll, "degreesLongitude", None)
        if isinstance(lat, (float, int)) and isinstance(lng, (float, int)):
            return f"[live location] {float(lat):.6f},{float(lng):.6f}"
        return "[live location]"

    # Stickers.
    if has_field_fn is not None and has_field_fn("stickerMessage"):
        return "[sticker]"

    return None


def generate_participant_hash_v2(participants: list[str]) -> str:
    """
    Generate WhatsApp's participant hash (phash) used in multi-device fanout messages.

    Port of Baileys' `generateParticipantHashV2`:
    - sort participants
    - sha256 over concatenated JIDs (no separators)
    - base64, take first 6 chars
    - prefix with "2:"
    """

    parts = sorted([p for p in participants if p])
    digest = hashlib.sha256("".join(parts).encode("utf-8")).digest()
    b64 = base64.b64encode(digest).decode("ascii")
    return "2:" + b64[:6]
