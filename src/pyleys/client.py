from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import mimetypes
import secrets
import time
import urllib.error
import urllib.request
import uuid
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, ParamSpec, TypeVar, Unpack, cast, overload

from .auth.backends import SingleFileAuthState, SQLiteAuthState
from .auth.state import AuthenticationState, AuthStatePersistence
from .auth.store import MultiFileAuthState
from .crypto.aes import aes_decrypt_gcm, aes_encrypt_gcm
from .crypto.hkdf import hkdf_sha256
from .defaults import DEFAULT_ORIGIN, STATUS_JID
from .exceptions import (
    MediaDownloadError,
    MediaRetryError,
    MediaUploadError,
    SendRejectedError,
    TransportError,
)
from .media import (
    EncryptedMedia,
    build_upload_url,
    download_and_decrypt_media,
    encrypt_media_bytes,
    inflate_zlib,
    parse_upload_response,
    url_from_direct_path,
)
from .messages import (
    MessageUpsert,
    QuotedMessage,
    WAMessage,
    WAMessageKey,
    decode_wa_message_bytes,
    encode_wa_message_bytes,
    extract_message_text,
    extract_quoted_message,
    generate_participant_hash_v2,
)
from .messages.wa_message import normalize_message_content
from .signal import SignalRepository
from .socket import (
    CommunityGroups,
    CommunityMetadata,
    ConnectionUpdate,
    SocketConfig,
    WASocket,
    extract_community_groups,
    extract_community_metadata,
)
from .store import ChatInfo, ContactInfo, InMemoryStore, MessageInfo, SQLiteStore
from .types import (
    DecryptedMessage,
    EventHandler,
    MediaUpdate,
    MessageContent,
    SendOptions,
)
from .utils.asyncio import ensure_task
from .utils.events import Listener
from .wabinary import S_WHATSAPP_NET
from .wabinary.jid import jid_decode, jid_encode, jid_normalized_user
from .wabinary.types import BinaryNode

if TYPE_CHECKING:
    from .proto.WAProto_pb2 import Message as WAProtoMessage
    from .proto.WAProto_pb2 import WebMessageInfo as WAWebMessageInfo
    from .signal.repository import PreKeyBundle
else:
    from google.protobuf.message import Message as WAProtoMessage

    WAWebMessageInfo = WAProtoMessage


@dataclass(slots=True)
class ClientConfig:
    """High-level client configuration, including its WebSocket settings."""

    socket: SocketConfig = field(default_factory=SocketConfig)


@dataclass(frozen=True, slots=True)
class MediaUpload:
    """Uploaded media URL and path returned by WhatsApp's media service."""

    media_url: str
    direct_path: str


@dataclass(frozen=True, slots=True)
class NewsletterPicture:
    id: str | None = None
    direct_path: str | None = None


@dataclass(frozen=True, slots=True)
class NewsletterMetadata:
    id: str
    name: str
    description: str | None = None
    invite: str | None = None
    creation_time: int | None = None
    subscribers: int | None = None
    verification: str | None = None
    mute_state: str | None = None
    picture: NewsletterPicture | None = None


def _newsletter_metadata_from_payload(payload: Any) -> NewsletterMetadata | None:
    if not isinstance(payload, dict):
        return None
    if isinstance(payload.get("result"), dict):
        payload = payload["result"]
    newsletter_id = payload.get("id")
    if not isinstance(newsletter_id, str):
        return None
    thread = payload.get("thread_metadata")
    thread = thread if isinstance(thread, dict) else {}
    viewer = payload.get("viewer_metadata")
    viewer = viewer if isinstance(viewer, dict) else {}

    def _field_text(value: Any) -> str | None:
        if isinstance(value, dict):
            value = value.get("text")
        return value if isinstance(value, str) else None

    picture_value = thread.get("picture") or payload.get("picture")
    picture = None
    if isinstance(picture_value, dict):
        picture = NewsletterPicture(
            id=picture_value.get("id") if isinstance(picture_value.get("id"), str) else None,
            direct_path=(
                picture_value.get("direct_path") or picture_value.get("directPath")
                if isinstance(
                    picture_value.get("direct_path") or picture_value.get("directPath"), str
                )
                else None
            ),
        )
    creation_raw = thread.get("creation_time", payload.get("creation_time"))
    subscribers_raw = thread.get("subscribers_count", payload.get("subscribers"))
    try:
        creation_time = int(creation_raw) if creation_raw is not None else None
    except (TypeError, ValueError):
        creation_time = None
    try:
        subscribers = int(subscribers_raw) if subscribers_raw is not None else None
    except (TypeError, ValueError):
        subscribers = None
    name = _field_text(thread.get("name")) or _field_text(payload.get("name")) or ""
    description = _field_text(thread.get("description")) or _field_text(payload.get("description"))
    return NewsletterMetadata(
        id=newsletter_id,
        name=name,
        description=description,
        invite=(thread.get("invite") or payload.get("invite"))
        if isinstance(thread.get("invite") or payload.get("invite"), str)
        else None,
        creation_time=creation_time,
        subscribers=subscribers,
        verification=(thread.get("verification") or payload.get("verification"))
        if isinstance(thread.get("verification") or payload.get("verification"), str)
        else None,
        mute_state=(viewer.get("mute") or payload.get("mute_state"))
        if isinstance(viewer.get("mute") or payload.get("mute_state"), str)
        else None,
        picture=picture,
    )


ChatState = Literal["composing", "paused", "recording"]
P = ParamSpec("P")
R = TypeVar("R")


def _proto_message_key(proto: Any, key: WAMessageKey) -> Any:
    values = {"remoteJid": key.remote_jid, "id": key.id, "fromMe": key.from_me}
    if key.participant:
        values["participant"] = key.participant
    return proto.MessageKey(**values)


def _quoted_message_parts(
    quoted: WAMessage | QuotedMessage | WAMessageKey,
) -> tuple[WAMessageKey, WAProtoMessage | None]:
    if isinstance(quoted, (WAMessage, QuotedMessage)):
        return quoted.key, quoted.message
    if isinstance(quoted, WAMessageKey):
        return quoted, None
    raise TypeError("quoted must be a WAMessage, QuotedMessage, or WAMessageKey")


def _content_context_info(msg: Any) -> Any | None:
    if msg.HasField("conversation"):
        msg.extendedTextMessage.text = msg.conversation
        msg.ClearField("conversation")
    descriptor = getattr(msg, "DESCRIPTOR", None)
    if descriptor is None:
        return None
    for descriptor_field in descriptor.fields:
        if descriptor_field.message_type is None or descriptor_field.name in (
            "contextInfo",
            "messageContextInfo",
        ):
            continue
        try:
            if not msg.HasField(descriptor_field.name):
                continue
        except ValueError:
            continue
        inner = getattr(msg, descriptor_field.name)
        inner_descriptor = getattr(inner, "DESCRIPTOR", None)
        if inner_descriptor is not None and "contextInfo" in inner_descriptor.fields_by_name:
            return inner.contextInfo
    return None


def _populate_proto_message(target: Any, values: Mapping[str, Any]) -> None:
    """Copy a Pythonic mapping into a generated WAProto message, rejecting unknown fields."""
    fields = target.DESCRIPTOR.fields_by_name
    for name, value in values.items():
        field_name = "".join(
            part.capitalize() if i else part for i, part in enumerate(name.split("_"))
        )
        field_name = field_name[:1].lower() + field_name[1:]
        field = fields.get(field_name)
        if field is None:
            raise TypeError(f"unknown {target.DESCRIPTOR.name} field: {name}")
        if field.is_repeated:
            if not isinstance(value, (list, tuple)):
                raise TypeError(f"{name} must be a list")
            repeated = getattr(target, field_name)
            if field.message_type:
                for item in value:
                    if not isinstance(item, Mapping):
                        raise TypeError(f"{name} items must be mappings")
                    _populate_proto_message(repeated.add(), item)
            else:
                repeated.extend(value)
        elif field.message_type:
            if not isinstance(value, Mapping):
                raise TypeError(f"{name} must be a mapping")
            _populate_proto_message(getattr(target, field_name), value)
        elif field.enum_type and isinstance(value, str):
            enum_value = field.enum_type.values_by_name.get(value.upper())
            if enum_value is None:
                raise ValueError(f"unknown {field.enum_type.name} value for {name}: {value}")
            setattr(target, field_name, enum_value.number)
        else:
            setattr(target, field_name, value)


def _native_flow_button(button: Mapping[str, Any]) -> tuple[str, str]:
    """Return the WhatsApp native-flow name and its JSON parameter string."""
    name = button.get("name", button.get("type"))
    aliases = {"reply": "quick_reply", "url": "cta_url", "copy": "cta_copy", "call": "cta_call"}
    name = aliases.get(name, name)
    if not isinstance(name, str) or not name:
        raise TypeError("native-flow button requires a name")
    params = button.get("params")
    if params is None:
        params = {
            {"text": "display_text", "label": "display_text"}.get(key, key): value
            for key, value in button.items()
            if key not in {"name", "type", "params"}
        }
    if not isinstance(params, Mapping):
        raise TypeError("native-flow button params must be a mapping")
    return name, json.dumps(dict(params), ensure_ascii=False, separators=(",", ":"))


def _native_flow_biz_node() -> BinaryNode:
    return BinaryNode(
        tag="biz",
        attrs={
            "actual_actors": "2",
            "host_storage": "2",
            "privacy_mode_ts": str(int(time.time())),
        },
        content=[
            BinaryNode(
                tag="interactive",
                attrs={"type": "native_flow", "v": "1"},
                content=[BinaryNode(tag="native_flow", attrs={"v": "9", "name": "mixed"})],
            )
        ],
    )


def _list_biz_node() -> BinaryNode:
    return BinaryNode(
        tag="biz",
        attrs={
            "actual_actors": "2",
            "host_storage": "2",
            "privacy_mode_ts": str(int(time.time())),
        },
        content=[
            BinaryNode(tag="list", attrs={"v": "2", "type": "product_list"}),
            BinaryNode(
                tag="quality_control",
                attrs={"decision_id": secrets.token_hex(20), "source_type": "third_party"},
                content=[BinaryNode(tag="decision_source", attrs={"value": "df"})],
            ),
        ],
    )


def _node_child(node: BinaryNode | None, tag: str) -> BinaryNode | None:
    if node is None or not isinstance(node.content, list):
        return None
    return next(
        (child for child in node.content if isinstance(child, BinaryNode) and child.tag == tag),
        None,
    )


def _node_children(node: BinaryNode | None, tag: str) -> list[BinaryNode]:
    if node is None or not isinstance(node.content, list):
        return []
    return [child for child in node.content if isinstance(child, BinaryNode) and child.tag == tag]


class WhatsAppClient:
    """
    High-level async client facade.

    The intention is to keep a stable user-facing API here while the lower-level
    socket/protocol implementation evolves.
    """

    def __init__(
        self,
        *,
        auth: AuthenticationState,
        config: ClientConfig | None = None,
        store: InMemoryStore | None = None,
    ) -> None:
        self.config = config or ClientConfig()
        self.socket = WASocket(config=self.config.socket, auth=auth)
        self.signal = SignalRepository(auth)
        self.store = store or InMemoryStore()
        self.auth = auth
        self._app_state_lock = asyncio.Lock()
        self._app_patch_lock = asyncio.Lock()
        # Best-effort alternate-JID mapping (PN <-> LID) for decrypt/send fallbacks.
        # Keys/values are normalized user JIDs (no device).
        self._jid_alt: dict[str, str] = {}
        self._seed_jid_alternates_from_creds()
        self._seed_jid_alternates_from_store()

        # Install E2E + history-sync processing on top of stanza stream.
        self.socket.events.on_internal("stanza.message", self._schedule_message_stanza)

    @classmethod
    async def from_auth_folder(
        cls,
        folder: str,
        *,
        socket: SocketConfig | None = None,
        store_path: str | None = None,
    ) -> tuple[WhatsAppClient, MultiFileAuthState]:
        """
        Convenience constructor using a Baileys-like multi-file auth folder.

        Returns `(client, auth_state)` so callers can `await auth_state.save_creds()` on updates.
        """

        auth_dir = Path(folder).expanduser().resolve()
        auth_state = await MultiFileAuthState.load(str(auth_dir))
        auth = AuthenticationState(creds=auth_state.creds, keys=auth_state.keys)
        config = ClientConfig(socket=socket or SocketConfig())
        store = SQLiteStore(store_path or (auth_dir / "pyleys.sqlite3"))
        return cls(auth=auth, config=config, store=store), auth_state

    @classmethod
    async def from_auth_file(
        cls,
        path: str | Path,
        *,
        socket: SocketConfig | None = None,
        store_path: str | Path | None = None,
    ) -> tuple[WhatsAppClient, SingleFileAuthState]:
        """Load credentials and Signal keys from one JSON file."""
        auth_state = await SingleFileAuthState.load(path)
        auth = AuthenticationState(creds=auth_state.creds, keys=auth_state.keys)
        default_store = Path(path).expanduser().with_name("pyleys.sqlite3")
        store = SQLiteStore(store_path or default_store)
        config = ClientConfig(socket=socket or SocketConfig())
        return cls(auth=auth, config=config, store=store), auth_state

    @classmethod
    async def from_auth_database(
        cls,
        path: str | Path,
        *,
        socket: SocketConfig | None = None,
        store_path: str | Path | None = None,
    ) -> tuple[WhatsAppClient, SQLiteAuthState]:
        """Load credentials and Signal keys from a SQLite database."""
        auth_state = await SQLiteAuthState.load(path)
        auth = AuthenticationState(creds=auth_state.creds, keys=auth_state.keys)
        store = SQLiteStore(store_path or path)
        config = ClientConfig(socket=socket or SocketConfig())
        return cls(auth=auth, config=config, store=store), auth_state

    async def connect(self) -> None:
        """Connect and authenticate the WebSocket using the loaded auth state."""
        await self.socket.connect()

    async def request_pairing_code(self, phone_number: str) -> str:
        """Request a linked-device pairing code for an international phone number.

        Call after ``connect()``. The returned code is entered in WhatsApp's
        linked-device flow. Returns the formatted pairing code.
        """
        return await self.socket.request_pairing_code(phone_number)

    async def safety_request_pairing_code(self, phone_number: str) -> str | None:
        """Request a linked-device pairing code for an international phone number.

        Call after ``connect()``. The returned code is entered in WhatsApp's
        linked-device flow. Returns a formatted code and secures authentication.
        If it is already linked, the code will not be returned.
        """

        if not self.auth.creds.registered and self.auth.creds.me is None:
            return await self.request_pairing_code(phone_number)
        return None

    async def disconnect(self) -> None:
        """Close the WebSocket and stop background connection tasks."""
        await self.socket.close()

    @overload
    def on(
        self, event: Literal["messages.upsert"]
    ) -> Callable[[EventHandler[MessageUpsert]], EventHandler[MessageUpsert]]: ...

    @overload
    def on(
        self, event: Literal["messages.upsert"], listener: EventHandler[MessageUpsert]
    ) -> None: ...

    @overload
    def on(
        self, event: Literal["connection.update"]
    ) -> Callable[[EventHandler[ConnectionUpdate]], EventHandler[ConnectionUpdate]]: ...

    @overload
    def on(
        self, event: Literal["connection.update"], listener: EventHandler[ConnectionUpdate]
    ) -> None: ...

    @overload
    def on(
        self, event: Literal["message.decrypted"]
    ) -> Callable[[EventHandler[DecryptedMessage]], EventHandler[DecryptedMessage]]: ...

    @overload
    def on(
        self, event: Literal["message.decrypted"], listener: EventHandler[DecryptedMessage]
    ) -> None: ...

    @overload
    def on(
        self, event: Literal["stanza.call"]
    ) -> Callable[[EventHandler[BinaryNode]], EventHandler[BinaryNode]]: ...

    @overload
    def on(self, event: Literal["stanza.call"], listener: EventHandler[BinaryNode]) -> None: ...

    @overload
    def on(
        self, event: Literal["messages.media-update"]
    ) -> Callable[[EventHandler[list[MediaUpdate]]], EventHandler[list[MediaUpdate]]]: ...

    @overload
    def on(
        self, event: Literal["messages.media-update"], listener: EventHandler[list[MediaUpdate]]
    ) -> None: ...

    @overload
    def on(self, event: str) -> Callable[[Listener], Listener]: ...

    @overload
    def on(self, event: str, listener: Listener) -> None: ...

    def on(
        self, event: str, listener: Listener | None = None
    ) -> Listener | Callable[[Listener], Listener] | None:
        """Register an application event callback, delivered asynchronously in FIFO order.

        Pass ``listener`` to register it directly, or omit it to use this method
        as a decorator. Decorator use returns the original callback.

        Known events have typed payloads: ``messages.upsert`` receives
        :class:`MessageUpsert`, ``connection.update`` receives
        :class:`ConnectionUpdate`, and ``message.decrypted`` receives a mapping
        with ``id``, ``chat_jid``, ``sender_jid``, ``timestamp_s``, ``text``,
        and decoded protobuf ``message`` fields.
        """
        if listener is None:

            def decorator(handler: Listener) -> Listener:
                self.socket.events.on_public(event, handler)
                return handler

            return decorator
        self.socket.events.on_public(event, listener)
        return None

    @overload
    def once(
        self, event: Literal["messages.upsert"], listener: EventHandler[MessageUpsert]
    ) -> None: ...

    @overload
    def once(
        self, event: Literal["connection.update"], listener: EventHandler[ConnectionUpdate]
    ) -> None: ...

    @overload
    def once(
        self, event: Literal["message.decrypted"], listener: EventHandler[DecryptedMessage]
    ) -> None: ...

    @overload
    def once(self, event: Literal["stanza.call"], listener: EventHandler[BinaryNode]) -> None: ...

    @overload
    def once(
        self, event: Literal["messages.media-update"]
    ) -> Callable[[EventHandler[list[MediaUpdate]]], EventHandler[list[MediaUpdate]]]: ...

    @overload
    def once(
        self, event: Literal["messages.media-update"], listener: EventHandler[list[MediaUpdate]]
    ) -> None: ...

    @overload
    def once(self, event: str) -> Callable[[Listener], Listener]: ...

    @overload
    def once(self, event: str, listener: Listener) -> None: ...

    def once(
        self, event: str, listener: Listener | None = None
    ) -> Callable[[Listener], Listener] | None:
        """Register a callback that is removed after its first matching event."""
        if listener is None:

            def decorator(handler: Listener) -> Listener:
                self.socket.events.once_public(event, handler)
                return handler

            return decorator
        self.socket.events.once_public(event, listener)
        return None

    def off(self, event: str, listener: Listener) -> None:
        """Unregister one application callback."""
        self.socket.events.off_public(event, listener)

    def remove_all_listeners(self, event: str | None = None) -> None:
        """Remove application callbacks for one event, or for every event."""
        self.socket.events.remove_public_listeners(event)

    @overload
    async def wait_for(
        self,
        event: Literal["messages.upsert"],
        *,
        predicate: Callable[[MessageUpsert], bool] | None = None,
        timeout_s: float | None = None,
    ) -> MessageUpsert: ...

    @overload
    async def wait_for(
        self,
        event: Literal["connection.update"],
        *,
        predicate: Callable[[ConnectionUpdate], bool] | None = None,
        timeout_s: float | None = None,
    ) -> ConnectionUpdate: ...

    @overload
    async def wait_for(
        self,
        event: Literal["message.decrypted"],
        *,
        predicate: Callable[[DecryptedMessage], bool] | None = None,
        timeout_s: float | None = None,
    ) -> DecryptedMessage: ...

    @overload
    async def wait_for(
        self,
        event: Literal["stanza.call"],
        *,
        predicate: Callable[[BinaryNode], bool] | None = None,
        timeout_s: float | None = None,
    ) -> BinaryNode: ...

    @overload
    async def wait_for(
        self, event: str, *, predicate: Any = None, timeout_s: float | None = None
    ) -> Any: ...

    async def wait_for(
        self,
        event: str,
        *,
        predicate: Any = None,
        timeout_s: float | None = None,
    ) -> Any:
        """Wait for an event and return its payload; raise ``TimeoutError`` on timeout."""
        return await self.socket.events.wait_for(event, predicate=predicate, timeout_s=timeout_s)

    def buffer(self) -> None:
        """Start buffering and consolidating Baileys-style state events."""
        self.socket.events.buffer()

    def flush(self) -> bool:
        """End one buffer scope and enqueue its consolidated event batch, if ready."""
        return self.socket.events.flush()

    def process(
        self, handler: Callable[[dict[str, Any]], Awaitable[None] | None]
    ) -> Callable[[], None]:
        """Register a handler for consolidated event batches; return a remover."""
        return self.socket.events.process(handler)

    def create_buffered_function(
        self,
        work: Callable[P, Awaitable[R]] | None = None,
    ) -> (
        Callable[P, Awaitable[R]] | Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]
    ):
        """Wrap async work so its emitted state events are buffered until it finishes."""
        if not work:

            def decorator(work: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
                return self.socket.events.create_buffered_function(work)

            return decorator
        return self.socket.events.create_buffered_function(work)

    def iter_messages(self) -> AsyncIterator[MessageUpsert]:
        """Return an async iterator of incoming message batches."""
        queue: asyncio.Queue[MessageUpsert] = asyncio.Queue()

        def enqueue(upsert: MessageUpsert) -> None:
            queue.put_nowait(upsert)

        self.on("messages.upsert", enqueue)

        async def iterate() -> AsyncIterator[MessageUpsert]:
            try:
                while True:
                    yield await queue.get()
            finally:
                self.socket.events.off("messages.upsert", enqueue)

        return iterate()

    def _seed_jid_alternates_from_creds(self) -> None:
        me = self.socket.auth.creds.me
        if not me or not me.id or not me.lid:
            return

        pn = jid_normalized_user(me.id)
        lid = jid_normalized_user(me.lid)
        if pn and lid and pn != lid:
            self._remember_jid_mapping(pn, lid)

    def _seed_jid_alternates_from_store(self) -> None:
        for item in (*self.store.list_chats(), *self.store.list_contacts()):
            pn_jid = getattr(item, "pn_jid", None)
            lid_jid = getattr(item, "lid_jid", None)
            jid = getattr(item, "jid", None)
            if jid and jid.endswith("@lid") and pn_jid:
                lid_jid = lid_jid or jid
            elif jid and jid.endswith("@s.whatsapp.net") and lid_jid:
                pn_jid = pn_jid or jid
            if pn_jid and lid_jid:
                self._remember_jid_mapping(pn_jid, lid_jid)

    def _schedule_message_stanza(self, stanza: BinaryNode) -> None:
        ensure_task(self._on_message_stanza(stanza), name="pyleys.process_message_stanza")

    def _remember_jid_mapping(self, a: str, b: str) -> None:
        a_norm = jid_normalized_user(a) or a
        b_norm = jid_normalized_user(b) or b
        if not a_norm or not b_norm or a_norm == b_norm:
            return
        self._jid_alt[a_norm] = b_norm
        self._jid_alt[b_norm] = a_norm

    def _alt_jid_preserve_device(self, jid: str) -> str | None:
        dec = jid_decode(jid)
        if not dec or not dec.user or not dec.server:
            return None
        base = jid_normalized_user(jid) or jid_encode(dec.user, dec.server)
        alt_base = self._jid_alt.get(base)
        if not alt_base:
            return None
        alt_dec = jid_decode(alt_base)
        if not alt_dec or not alt_dec.user or not alt_dec.server:
            return None
        return jid_encode(alt_dec.user, alt_dec.server, dec.device)

    def _is_user_like_jid(self, jid: str | None) -> bool:
        """
        True for 1:1 user JIDs (PN/LID), false for group/newsletter/etc.
        """

        norm = jid_normalized_user(jid)
        if not norm:
            return False
        dec = jid_decode(norm)
        if not dec or not dec.server:
            return False
        return dec.server in ("s.whatsapp.net", "lid", "hosted", "hosted.lid")

    def _upsert_contact_info(
        self,
        jid: str,
        *,
        name: str | None = None,
        notify: str | None = None,
        pn_jid: str | None = None,
        lid_jid: str | None = None,
        img_url: str | None = None,
        status: str | None = None,
    ) -> None:
        if not jid:
            return
        base = jid_normalized_user(jid) or jid
        self.store.upsert_contact(
            ContactInfo(
                jid=base,
                name=name or None,
                notify=notify or None,
                pn_jid=pn_jid or None,
                lid_jid=lid_jid or None,
                img_url=img_url or None,
                status=status if status is not None else None,
            )
        )
        alt = self._jid_alt.get(base)
        if alt:
            self.store.upsert_contact(
                ContactInfo(
                    jid=alt,
                    name=name or None,
                    notify=notify or None,
                    pn_jid=pn_jid or None,
                    lid_jid=lid_jid or None,
                    img_url=img_url or None,
                    status=status if status is not None else None,
                )
            )

    def get_contact(self, jid: str) -> ContactInfo | None:
        """
        Return best-effort contact metadata for a user JID, if known locally.

        This is populated from:
        - history sync conversation entries (displayName/name/username)
        - incoming message stanzas (`notify` push names)
        - explicit profile fetches (e.g. profile picture URL)
        """

        if not jid:
            return None
        base = jid_normalized_user(jid)
        if not base:
            number = jid.strip().lstrip("+")
            base = jid_encode(number, "s.whatsapp.net") if number.isdecimal() else jid

        alt = self._jid_alt.get(base)
        lookup_jids = list(dict.fromkeys((base, alt or "")))
        contacts: list[ContactInfo] = [
            contact
            for key in lookup_jids
            if key and (contact := self.store.get_contact(key)) is not None
        ]
        chats: list[ChatInfo] = [
            chat for key in lookup_jids if key and (chat := self.store.get_chat(key)) is not None
        ]
        if not contacts and not chats:
            return None
        if (
            len(contacts) == 1
            and not any(chat.name for chat in chats)
            and not any(
                (
                    contacts[0].name,
                    contacts[0].notify,
                    contacts[0].verified_name,
                    contacts[0].img_url,
                )
            )
        ):
            return contacts[0]

        # A blank PN/LID row should not hide the populated alias on its alternate JID.
        return ContactInfo(
            jid=base,
            name=next((item.name for item in contacts if item.name), None)
            or next((item.name for item in chats if item.name), None),
            notify=next((item.notify for item in contacts if item.notify), None),
            verified_name=next(
                (item.verified_name for item in contacts if item.verified_name), None
            ),
            pn_jid=next((item.pn_jid for item in contacts if item.pn_jid), None)
            or next((item.pn_jid for item in chats if item.pn_jid), None),
            lid_jid=next((item.lid_jid for item in contacts if item.lid_jid), None)
            or next((item.lid_jid for item in chats if item.lid_jid), None),
            img_url=next((item.img_url for item in contacts if item.img_url), None),
            status=next((item.status for item in contacts if item.status is not None), None),
        )

    def find_message(self, chat_jid: str, message_id: str) -> MessageInfo | None:
        """Return a locally cached message by chat JID and message ID."""
        return self.store.find_message(chat_jid, message_id)

    def search_messages(
        self, query: str, *, chat_jid: str | None = None, limit: int = 50
    ) -> list[MessageInfo]:
        """Search locally cached message text; this does not query WhatsApp servers."""
        return self.store.search_messages(query, chat_jid=chat_jid, limit=limit)

    def get_display_name(self, jid: str) -> str | None:
        """
        Best-effort display name resolution for a JID.

        For 1:1 JIDs, prefers history-sync names (often your saved contact name),
        then the contact's push name (stanza `notify`).
        For groups, returns the chat name if available.
        """

        base = jid_normalized_user(jid) or jid

        if not self._is_user_like_jid(base):
            chat = self.store.get_chat(base)
            return chat.name if chat and chat.name else None

        contact = self.get_contact(base)
        if contact:
            return contact.display_name

        chat = self.store.get_chat(base)
        return chat.name if chat and chat.name else None

    async def resolve_group_name(self, jid: str) -> str | None:
        """Fetch one group's metadata and cache its WhatsApp subject locally."""

        if not jid.endswith("@g.us"):
            raise ValueError("group name resolution requires a @g.us JID")

        metadata = await self.socket.group_metadata(jid)
        self.store.upsert_chat(ChatInfo(jid=jid, name=metadata.subject))
        if metadata.id != jid:
            self.store.upsert_chat(ChatInfo(jid=metadata.id, name=metadata.subject))
        return metadata.subject

    async def _group_query(
        self, jid: str, action: Literal["get", "set"], content: list[BinaryNode]
    ) -> BinaryNode:
        return await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": jid, "type": action, "xmlns": "w:g2"},
                content=content,
            )
        )

    async def create_group(self, subject: str, participants: list[str]) -> BinaryNode:
        """Create a group and return WhatsApp's group response node."""
        if not subject or not participants:
            raise ValueError("subject and at least one participant are required")
        return await self._group_query(
            "@g.us",
            "set",
            [
                BinaryNode(
                    tag="create",
                    attrs={"subject": subject, "key": secrets.token_hex(8)},
                    content=[
                        BinaryNode(tag="participant", attrs={"jid": jid}) for jid in participants
                    ],
                )
            ],
        )

    async def leave_group(self, jid: str) -> None:
        """Leave the group identified by its ``@g.us`` JID."""
        await self._group_query(
            "@g.us",
            "set",
            [
                BinaryNode(
                    tag="leave", attrs={}, content=[BinaryNode(tag="group", attrs={"id": jid})]
                )
            ],
        )

    async def update_group_subject(self, jid: str, subject: str) -> None:
        """Set the subject/title of a group."""
        await self._group_query(
            jid, "set", [BinaryNode(tag="subject", attrs={}, content=subject.encode("utf-8"))]
        )
        await self.socket.events.emit("groups.update", [{"id": jid, "subject": subject}])

    async def update_group_description(self, jid: str, description: str | None) -> None:
        """Set or remove a group's description."""
        metadata = await self.socket.group_metadata(jid)
        attrs = {"id": secrets.token_hex(6)} if description is not None else {"delete": "true"}
        if metadata.description_id:
            attrs["prev"] = metadata.description_id
        content = (
            [BinaryNode(tag="body", attrs={}, content=description.encode("utf-8"))]
            if description is not None
            else None
        )
        await self._group_query(
            jid, "set", [BinaryNode(tag="description", attrs=attrs, content=content)]
        )
        await self.socket.events.emit("groups.update", [{"id": jid, "desc": description}])

    async def update_group_setting(
        self, jid: str, setting: Literal["announcement", "not_announcement", "locked", "unlocked"]
    ) -> None:
        """Change who can send messages or edit group information."""
        if setting not in {"announcement", "not_announcement", "locked", "unlocked"}:
            raise ValueError("unsupported group setting")
        await self._group_query(jid, "set", [BinaryNode(tag=setting, attrs={})])
        field, value = (
            ("announce", True)
            if setting == "announcement"
            else ("announce", False)
            if setting == "not_announcement"
            else ("restrict", True)
            if setting == "locked"
            else ("restrict", False)
        )
        await self.socket.events.emit("groups.update", [{"id": jid, field: value}])

    async def update_group_member_add_mode(
        self, jid: str, mode: Literal["admin_add", "all_member_add"]
    ) -> None:
        """Set whether admins or all members can add participants."""
        if mode not in {"admin_add", "all_member_add"}:
            raise ValueError("unsupported member add mode")
        await self._group_query(
            jid, "set", [BinaryNode(tag="member_add_mode", attrs={}, content=mode)]
        )
        await self.socket.events.emit("groups.update", [{"id": jid, "member_add_mode": mode}])

    async def update_group_join_approval_mode(self, jid: str, enabled: bool) -> None:
        """Require admin approval for new participants joining via invite."""
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a bool")
        await self._group_query(
            jid,
            "set",
            [
                BinaryNode(
                    tag="membership_approval_mode",
                    attrs={},
                    content=[
                        BinaryNode(tag="group_join", attrs={"state": "on" if enabled else "off"})
                    ],
                )
            ],
        )
        await self.socket.events.emit("groups.update", [{"id": jid, "join_approval_mode": enabled}])

    async def update_group_participants(
        self,
        jid: str,
        participants: list[str],
        action: Literal["add", "remove", "promote", "demote"],
    ) -> BinaryNode:
        """Apply a participant action and return WhatsApp's protocol response node."""
        if action not in {"add", "remove", "promote", "demote"}:
            raise ValueError("unsupported participant action")
        result = await self._group_query(
            jid,
            "set",
            [
                BinaryNode(
                    tag=action,
                    attrs={},
                    content=[BinaryNode(tag="participant", attrs={"jid": p}) for p in participants],
                )
            ],
        )
        me = self.socket.auth.creds.me
        await self.socket.events.emit(
            "group-participants.update",
            {
                "id": jid,
                "author": me.id if me else "",
                "participants": [{"id": participant} for participant in participants],
                "action": action,
            },
        )
        return result

    async def group_join_requests(self, jid: str) -> list[dict[str, str]]:
        """Return pending requests to join a group that requires admin approval."""
        response = await self._group_query(
            jid, "get", [BinaryNode(tag="membership_approval_requests", attrs={})]
        )
        node = _node_child(response, "membership_approval_requests")
        return [dict(item.attrs) for item in _node_children(node, "membership_approval_request")]

    async def update_group_join_requests(
        self, jid: str, participants: list[str], action: Literal["approve", "reject"]
    ) -> list[dict[str, str]]:
        """Approve or reject pending group join requests and return per-participant results."""
        if action not in {"approve", "reject"}:
            raise ValueError("action must be 'approve' or 'reject'")
        response = await self._group_query(
            jid,
            "set",
            [
                BinaryNode(
                    tag="membership_requests_action",
                    attrs={},
                    content=[
                        BinaryNode(
                            tag=action,
                            attrs={},
                            content=[
                                BinaryNode(tag="participant", attrs={"jid": item})
                                for item in participants
                            ],
                        )
                    ],
                )
            ],
        )
        request_node = _node_child(response, "membership_requests_action")
        action_node = _node_child(request_node, action)
        results = [dict(item.attrs) for item in _node_children(action_node, "participant")]
        me = self.socket.auth.creds.me
        for item in results:
            participant = item.get("jid")
            if participant:
                await self.socket.events.emit(
                    "group.join-request",
                    {
                        "id": jid,
                        "author": me.id if me else "",
                        "participant": participant,
                        "action": action,
                        "method": "invite_link",
                    },
                )
        return results

    async def fetch_all_groups(self) -> dict[str, Any]:
        """Fetch participating group metadata, keyed by group JID."""
        response = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": "@g.us", "xmlns": "w:g2", "type": "get"},
                content=[
                    BinaryNode(
                        tag="participating",
                        attrs={},
                        content=[
                            BinaryNode(tag="participants", attrs={}),
                            BinaryNode(tag="description", attrs={}),
                        ],
                    )
                ],
            )
        )
        groups = _node_child(response, "groups")
        result: dict[str, Any] = {}
        for group in _node_children(groups, "group"):
            group_id = group.attrs.get("id")
            if not group_id:
                continue
            if "@" not in group_id:
                from .wabinary.jid import jid_encode

                group_id = jid_encode(group_id, "g.us")
            result[group_id] = await self.socket.group_metadata(group_id)
        return result

    async def group_invite_code(self, jid: str) -> str | None:
        """Fetch the current invite code, or ``None`` if no code is returned."""
        result = await self._group_query(jid, "get", [BinaryNode(tag="invite", attrs={})])
        invite = next(
            (n for n in result.content or [] if isinstance(n, BinaryNode) and n.tag == "invite"),
            None,
        )
        return invite.attrs.get("code") if invite else None

    async def revoke_group_invite(self, jid: str) -> str | None:
        """Rotate a group's invite code and return its new code if provided."""
        result = await self._group_query(jid, "set", [BinaryNode(tag="invite", attrs={})])
        invite = next(
            (n for n in result.content or [] if isinstance(n, BinaryNode) and n.tag == "invite"),
            None,
        )
        return invite.attrs.get("code") if invite else None

    async def accept_group_invite(self, code: str) -> str | None:
        """Join a group using an invite code and return its JID when provided."""
        result = await self._group_query(
            "@g.us", "set", [BinaryNode(tag="invite", attrs={"code": code})]
        )
        group = next(
            (n for n in result.content or [] if isinstance(n, BinaryNode) and n.tag == "group"),
            None,
        )
        return group.attrs.get("jid") if group else None

    async def community_metadata(self, jid: str) -> CommunityMetadata:
        """Fetch community metadata, including its linked parent/general chat."""
        response = await self._group_query(
            jid, "get", [BinaryNode(tag="query", attrs={"request": "interactive"})]
        )
        return extract_community_metadata(response)

    async def fetch_all_communities(self) -> dict[str, CommunityMetadata]:
        """Fetch participating communities, keyed by community JID."""
        response = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": "@g.us", "xmlns": "w:g2", "type": "get"},
                content=[
                    BinaryNode(
                        tag="participating",
                        attrs={},
                        content=[
                            BinaryNode(tag="participants", attrs={}),
                            BinaryNode(tag="description", attrs={}),
                        ],
                    )
                ],
            )
        )
        communities = _node_child(response, "communities")
        result: dict[str, CommunityMetadata] = {}
        for community in _node_children(communities, "community"):
            metadata = extract_community_metadata(
                BinaryNode(tag="result", attrs={}, content=[community])
            )
            result[metadata.id] = metadata
        return result

    async def create_community(self, subject: str, description: str = "") -> CommunityMetadata:
        """Create a community with its general chat and return parsed metadata."""
        content = [
            BinaryNode(
                tag="description",
                attrs={"id": secrets.token_hex(6)},
                content=[BinaryNode(tag="body", attrs={}, content=description.encode("utf-8"))],
            ),
            BinaryNode(
                tag="parent", attrs={"default_membership_approval_mode": "request_required"}
            ),
            BinaryNode(tag="allow_non_admin_sub_group_creation", attrs={}),
            BinaryNode(tag="create_general_chat", attrs={}),
        ]
        response = await self._group_query(
            "@g.us", "set", [BinaryNode(tag="create", attrs={"subject": subject}, content=content)]
        )
        return extract_community_metadata(response)

    async def create_community_group(
        self, subject: str, participants: list[str], community_jid: str
    ) -> CommunityMetadata:
        """Create a subgroup linked to a community and return its metadata."""
        content = [BinaryNode(tag="participant", attrs={"jid": jid}) for jid in participants]
        content.append(BinaryNode(tag="linked_parent", attrs={"jid": community_jid}))
        response = await self._group_query(
            "@g.us",
            "set",
            [
                BinaryNode(
                    tag="create",
                    attrs={"subject": subject, "key": secrets.token_hex(8)},
                    content=content,
                )
            ],
        )
        return extract_community_metadata(response)

    async def leave_community(self, jid: str) -> None:
        await self._group_query(
            "@g.us",
            "set",
            [
                BinaryNode(
                    tag="leave", attrs={}, content=[BinaryNode(tag="community", attrs={"id": jid})]
                )
            ],
        )

    async def update_community_subject(self, jid: str, subject: str) -> None:
        await self._group_query(
            jid, "set", [BinaryNode(tag="subject", attrs={}, content=subject.encode("utf-8"))]
        )

    async def update_community_description(self, jid: str, description: str | None) -> None:
        metadata = await self.community_metadata(jid)
        attrs = {"id": secrets.token_hex(6)} if description is not None else {"delete": "true"}
        if metadata.description_id:
            attrs["prev"] = metadata.description_id
        content = (
            [BinaryNode(tag="body", attrs={}, content=description.encode("utf-8"))]
            if description is not None
            else None
        )
        await self._group_query(
            jid, "set", [BinaryNode(tag="description", attrs=attrs, content=content)]
        )

    async def link_community_group(self, group_jid: str, community_jid: str) -> None:
        await self._group_query(
            community_jid,
            "set",
            [
                BinaryNode(
                    tag="links",
                    attrs={},
                    content=[
                        BinaryNode(
                            tag="link",
                            attrs={"link_type": "sub_group"},
                            content=[BinaryNode(tag="group", attrs={"jid": group_jid})],
                        )
                    ],
                )
            ],
        )

    async def unlink_community_group(self, group_jid: str, community_jid: str) -> None:
        await self._group_query(
            community_jid,
            "set",
            [
                BinaryNode(
                    tag="unlink",
                    attrs={"unlink_type": "sub_group"},
                    content=[BinaryNode(tag="group", attrs={"jid": group_jid})],
                )
            ],
        )

    async def fetch_community_groups(self, jid: str) -> CommunityGroups:
        metadata = await self.community_metadata(jid)
        community_jid = metadata.linked_parent or metadata.id
        response = await self._group_query(
            community_jid, "get", [BinaryNode(tag="sub_groups", attrs={})]
        )
        return extract_community_groups(response, community_jid, metadata.linked_parent is None)

    async def update_community_participants(
        self,
        jid: str,
        participants: list[str],
        action: Literal["add", "remove", "promote", "demote"],
    ) -> list[dict[str, str | BinaryNode | None]]:
        """Add, remove, promote, or demote members; server permissions apply."""
        if action not in {"add", "remove", "promote", "demote"}:
            raise ValueError("unsupported participant action")
        attrs = {"linked_groups": "true"} if action == "remove" else {}
        response = await self._group_query(
            jid,
            "set",
            [
                BinaryNode(
                    tag=action,
                    attrs=attrs,
                    content=[
                        BinaryNode(tag="participant", attrs={"jid": item}) for item in participants
                    ],
                )
            ],
        )
        result = next(
            (
                node
                for node in response.content or []
                if isinstance(node, BinaryNode) and node.tag == action
            ),
            None,
        )
        if not result or not isinstance(result.content, list):
            return []
        return [
            {
                "jid": node.attrs.get("jid"),
                "status": node.attrs.get("error", "200"),
                "content": node,
            }
            for node in result.content
            if isinstance(node, BinaryNode) and node.tag == "participant"
        ]

    async def community_invite_code(self, jid: str) -> str | None:
        response = await self._group_query(jid, "get", [BinaryNode(tag="invite", attrs={})])
        invite = next(
            (
                node
                for node in response.content or []
                if isinstance(node, BinaryNode) and node.tag == "invite"
            ),
            None,
        )
        return invite.attrs.get("code") if invite else None

    async def revoke_community_invite(self, jid: str) -> str | None:
        response = await self._group_query(jid, "set", [BinaryNode(tag="invite", attrs={})])
        invite = next(
            (
                node
                for node in response.content or []
                if isinstance(node, BinaryNode) and node.tag == "invite"
            ),
            None,
        )
        return invite.attrs.get("code") if invite else None

    async def accept_community_invite(self, code: str) -> str | None:
        response = await self._group_query(
            "@g.us", "set", [BinaryNode(tag="invite", attrs={"code": code})]
        )
        community = next(
            (
                node
                for node in response.content or []
                if isinstance(node, BinaryNode) and node.tag == "community"
            ),
            None,
        )
        return community.attrs.get("jid") if community else None

    async def community_invite_info(self, code: str) -> CommunityMetadata:
        response = await self._group_query(
            "@g.us", "get", [BinaryNode(tag="invite", attrs={"code": code})]
        )
        return extract_community_metadata(response)

    async def fetch_privacy_settings(self) -> dict[str, str]:
        """Fetch account privacy settings keyed by WhatsApp category name."""
        response = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"xmlns": "privacy", "to": S_WHATSAPP_NET, "type": "get"},
                content=[BinaryNode(tag="privacy", attrs={})],
            )
        )
        privacy = _node_child(response, "privacy")
        return {
            category.attrs["name"]: category.attrs["value"]
            for category in _node_children(privacy, "category")
            if category.attrs.get("name") and category.attrs.get("value")
        }

    async def update_privacy_setting(self, name: str, value: str) -> None:
        """Update one supported privacy category using WhatsApp's privacy IQ."""
        categories = {
            "messages",
            "calladd",
            "last",
            "online",
            "profile",
            "status",
            "readreceipts",
            "groupadd",
        }
        if name not in categories:
            raise ValueError(f"unsupported privacy category: {name}")
        if not value:
            raise ValueError("value must not be empty")
        await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"xmlns": "privacy", "to": S_WHATSAPP_NET, "type": "set"},
                content=[
                    BinaryNode(
                        tag="privacy",
                        attrs={},
                        content=[BinaryNode(tag="category", attrs={"name": name, "value": value})],
                    )
                ],
            )
        )

    async def update_messages_privacy(self, value: str) -> None:
        await self.update_privacy_setting("messages", value)

    async def update_call_privacy(self, value: str) -> None:
        await self.update_privacy_setting("calladd", value)

    async def update_last_seen_privacy(self, value: str) -> None:
        await self.update_privacy_setting("last", value)

    async def update_online_privacy(self, value: str) -> None:
        await self.update_privacy_setting("online", value)

    async def update_profile_picture_privacy(self, value: str) -> None:
        await self.update_privacy_setting("profile", value)

    async def update_status_privacy(self, value: str) -> None:
        await self.update_privacy_setting("status", value)

    async def update_read_receipts_privacy(self, value: str) -> None:
        await self.update_privacy_setting("readreceipts", value)

    async def update_groups_add_privacy(self, value: str) -> None:
        await self.update_privacy_setting("groupadd", value)

    async def fetch_blocklist(self) -> list[str]:
        """Fetch blocked user JIDs."""
        response = await self.socket.query(
            BinaryNode(tag="iq", attrs={"xmlns": "blocklist", "to": S_WHATSAPP_NET, "type": "get"})
        )
        blocklist = [
            item.attrs["jid"]
            for item in _node_children(_node_child(response, "list"), "item")
            if item.attrs.get("jid")
        ]
        await self.socket.events.emit("blocklist.set", {"blocklist": blocklist})
        return blocklist

    async def update_block_status(self, jid: str, action: Literal["block", "unblock"]) -> None:
        """Block or unblock a contact, resolving PN/LID pairs learned by this client."""
        if action not in {"block", "unblock"}:
            raise ValueError("action must be 'block' or 'unblock'")
        normalized = jid_normalized_user(jid)
        decoded = jid_decode(normalized)
        if not decoded or decoded.server not in {"s.whatsapp.net", "lid", "hosted", "hosted.lid"}:
            raise ValueError("jid must identify a WhatsApp user")

        alternate = self._jid_alt.get(normalized)
        phone_jid: str | None
        lid_jid: str | None
        if decoded.server in {"lid", "hosted.lid"}:
            lid_jid = normalized
            phone_jid = alternate
        else:
            phone_jid = normalized
            alternate_decoded = jid_decode(alternate) if alternate else None
            lid_jid = (
                alternate
                if alternate_decoded and alternate_decoded.server in {"lid", "hosted.lid"}
                else None
            )
        if not lid_jid:
            raise ValueError(
                "cannot resolve this contact's LID; receive a message from the contact first"
            )

        attrs = {"action": action, "jid": lid_jid}
        if action == "block":
            if not phone_jid:
                raise ValueError("cannot resolve this contact's phone JID for blocking")
            attrs["pn_jid"] = phone_jid
        await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"xmlns": "blocklist", "to": S_WHATSAPP_NET, "type": "set"},
                content=[
                    BinaryNode(
                        tag="blocklist", attrs={}, content=[BinaryNode(tag="item", attrs=attrs)]
                    )
                ],
            )
        )
        await self.socket.events.emit(
            "blocklist.update",
            {"blocklist": [normalized], "type": "add" if action == "block" else "remove"},
        )

    async def update_default_disappearing_mode(self, duration_s: int) -> None:
        """Set the default disappearing-message duration in seconds; use zero to disable."""
        if not isinstance(duration_s, int) or duration_s < 0:
            raise ValueError("duration_s must be a non-negative integer")
        await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"xmlns": "disappearing_mode", "to": S_WHATSAPP_NET, "type": "set"},
                content=[BinaryNode(tag="disappearing_mode", attrs={"duration": str(duration_s)})],
            )
        )

    async def _send_app_state_patch(
        self, collection: str, index: list[str], action: Any, *, api_version: int
    ) -> None:
        """Encrypt and submit one single-action app-state patch."""
        from .appstate.keys import expand_app_state_keys
        from .appstate.lthash import WAPATCH_INTEGRITY
        from .appstate.processor import HashState
        from .crypto.aes import aes_encrypt_cbc_pkcs7
        from .proto import WAProto_pb2 as proto

        async with self._app_patch_lock:
            await self.resync_app_state(collections=[collection])
            key_id = self.socket.auth.creds.my_app_state_key_id
            if not key_id:
                raise RuntimeError("app-state sync key is unavailable")
            try:
                key_id_bytes = base64.b64decode(key_id, validate=True)
            except ValueError as exc:
                raise RuntimeError("app-state sync key ID is malformed") from exc
            stored = await self.socket.auth.keys.get("app-state-sync-key", [key_id])
            raw_key = stored.get(key_id)
            if not isinstance(raw_key, (bytes, bytearray, memoryview)):
                raise RuntimeError("app-state sync key data is unavailable")
            key_data = proto.Message.AppStateSyncKeyData()
            key_data.ParseFromString(bytes(raw_key))
            keys = expand_app_state_keys(bytes(key_data.keyData))
            versions = await self.socket.auth.keys.get("app-state-sync-version", [collection])
            state = HashState.from_store(versions.get(collection))

            index_bytes = json.dumps(index, separators=(",", ":")).encode("utf-8")
            sync_action = proto.SyncActionValue()
            sync_action.CopyFrom(action)
            sync_action.timestamp = int(time.time() * 1000)
            data = proto.SyncActionData(index=index_bytes, version=api_version)
            data.value.CopyFrom(sync_action)
            iv = secrets.token_bytes(16)
            encrypted_value = iv + aes_encrypt_cbc_pkcs7(
                data.SerializeToString(), key=keys.value_encryption, iv=iv
            )

            index_mac = hmac.new(keys.index, index_bytes, hashlib.sha256).digest()
            operation_byte = b"\x01"  # SyncdOperation.SET
            mac_input = (
                operation_byte
                + key_id_bytes
                + encrypted_value
                + bytes(7)
                + bytes([1 + len(key_id_bytes)])
            )
            value_mac = hmac.new(keys.value_mac, mac_input, hashlib.sha512).digest()[:32]

            index_key = base64.b64encode(index_mac).decode("ascii")
            old_value_mac = state.indexValueMap.get(index_key)
            hash_bytes = bytearray(state.hash)
            WAPATCH_INTEGRITY.subtract_then_add_in_place(
                hash_bytes,
                subtract=[old_value_mac] if old_value_mac else [],
                add=[value_mac],
            )
            state.hash = bytes(hash_bytes)
            state.version += 1
            state.indexValueMap[index_key] = value_mac

            version_bytes = state.version.to_bytes(8, "big")
            snapshot_mac = hmac.new(
                keys.snapshot_mac, state.hash + version_bytes + collection.encode(), hashlib.sha256
            ).digest()
            patch_mac = hmac.new(
                keys.patch_mac,
                snapshot_mac + value_mac + version_bytes + collection.encode(),
                hashlib.sha256,
            ).digest()

            patch = proto.SyncdPatch(snapshotMac=snapshot_mac, patchMac=patch_mac)
            patch.keyId.id = key_id_bytes
            mutation = patch.mutations.add(operation=proto.SyncdMutation.SyncdOperation.SET)
            mutation.record.index.blob = index_mac
            mutation.record.value.blob = encrypted_value + value_mac
            mutation.record.keyId.id = key_id_bytes

            response = await self.socket.query(
                BinaryNode(
                    tag="iq",
                    attrs={"to": S_WHATSAPP_NET, "type": "set", "xmlns": "w:sync:app:state"},
                    content=[
                        BinaryNode(
                            tag="sync",
                            attrs={},
                            content=[
                                BinaryNode(
                                    tag="collection",
                                    attrs={
                                        "name": collection,
                                        "version": str(state.version - 1),
                                        "return_snapshot": "false",
                                    },
                                    content=[
                                        BinaryNode(
                                            tag="patch", attrs={}, content=patch.SerializeToString()
                                        )
                                    ],
                                )
                            ],
                        )
                    ],
                )
            )
            if response.attrs.get("type") == "error":
                raise TransportError(f"app-state patch rejected: {response.attrs}")
            await self.socket.auth.keys.set(
                {"app-state-sync-version": {collection: state.to_store()}}
            )

    async def archive_chat(
        self, jid: str, archived: bool = True, *, messages: list[WAMessage] | None = None
    ) -> None:
        from .proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        action.archiveChatAction.archived = archived
        if messages is not None:
            action.archiveChatAction.messageRange.CopyFrom(self._app_state_message_range(messages))
        await self._send_app_state_patch(
            "regular_low", ["archive", jid_normalized_user(jid) or jid], action, api_version=3
        )

    @staticmethod
    def _app_state_message_range(messages: list[WAMessage]) -> Any:
        from .proto import WAProto_pb2 as proto

        message_range = proto.SyncActionValue.SyncActionMessageRange()
        if not messages:
            return message_range
        message_range.lastMessageTimestamp = messages[-1].message_timestamp
        for message in messages:
            if not message.key.id or not message.key.remote_jid or not message.message_timestamp:
                raise ValueError("each message needs an id, chat JID, and timestamp")
            item = message_range.messages.add(timestamp=message.message_timestamp)
            item.key.CopyFrom(_proto_message_key(proto, message.key))
        return message_range

    async def mark_chat_read(
        self, jid: str, messages: list[WAMessage], *, read: bool = True
    ) -> None:
        from .proto import WAProto_pb2 as proto

        if not messages:
            raise ValueError("messages must include the affected chat range")
        action = proto.SyncActionValue()
        action.markChatAsReadAction.read = read
        action.markChatAsReadAction.messageRange.CopyFrom(self._app_state_message_range(messages))
        await self._send_app_state_patch(
            "regular_low",
            ["markChatAsRead", jid_normalized_user(jid) or jid],
            action,
            api_version=3,
        )

    async def delete_chat(self, jid: str, messages: list[WAMessage]) -> None:
        from .proto import WAProto_pb2 as proto

        if not messages:
            raise ValueError("messages must include the affected chat range")
        action = proto.SyncActionValue()
        action.deleteChatAction.messageRange.CopyFrom(self._app_state_message_range(messages))
        await self._send_app_state_patch(
            "regular_high",
            ["deleteChat", jid_normalized_user(jid) or jid, "1"],
            action,
            api_version=6,
        )

    async def clear_chat(self, jid: str, messages: list[WAMessage]) -> None:
        from .proto import WAProto_pb2 as proto

        if not messages:
            raise ValueError("messages must include the affected chat range")
        action = proto.SyncActionValue()
        action.clearChatAction.messageRange.CopyFrom(self._app_state_message_range(messages))
        await self._send_app_state_patch(
            "regular_high",
            ["clearChat", jid_normalized_user(jid) or jid, "1", "0"],
            action,
            api_version=6,
        )

    async def delete_message_for_me(
        self, message: WAMessage, *, delete_media: bool = False
    ) -> None:
        from .proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        action.deleteMessageForMeAction.deleteMedia = delete_media
        action.deleteMessageForMeAction.messageTimestamp = message.message_timestamp
        key = message.key
        await self._send_app_state_patch(
            "regular_high",
            [
                "deleteMessageForMe",
                jid_normalized_user(key.remote_jid) or key.remote_jid,
                key.id,
                "1" if key.from_me else "0",
                "0",
            ],
            action,
            api_version=3,
        )

    async def mute_chat(self, jid: str, mute_until_ms: int = 0) -> None:
        from .proto import WAProto_pb2 as proto

        if mute_until_ms < 0:
            raise ValueError(
                "mute_until_ms must be zero or a future Unix timestamp in milliseconds"
            )
        action = proto.SyncActionValue()
        action.muteAction.muted = mute_until_ms != 0
        if mute_until_ms:
            action.muteAction.muteEndTimestamp = mute_until_ms
        await self._send_app_state_patch(
            "regular_high", ["mute", jid_normalized_user(jid) or jid], action, api_version=2
        )

    async def pin_chat(self, jid: str, pinned: bool = True) -> None:
        from .proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        action.pinAction.pinned = pinned
        await self._send_app_state_patch(
            "regular_low", ["pin_v1", jid_normalized_user(jid) or jid], action, api_version=5
        )

    async def star_message(
        self, jid: str, message_id: str, *, from_me: bool, starred: bool = True
    ) -> None:
        from .proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        action.starAction.starred = starred
        await self._send_app_state_patch(
            "regular_low",
            ["star", jid_normalized_user(jid) or jid, message_id, "1" if from_me else "0", "0"],
            action,
            api_version=2,
        )

    async def update_disable_link_previews_privacy(self, disabled: bool) -> None:
        from .proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        action.privacySettingDisableLinkPreviewsAction.isPreviewsDisabled = disabled
        await self._send_app_state_patch(
            "regular", ["setting_disableLinkPreviews"], action, api_version=8
        )

    async def add_or_edit_quick_reply(
        self, shortcut: str, message: str, *, timestamp: str | None = None
    ) -> str:
        """Create or update a WhatsApp quick reply and return its sync timestamp key."""
        from .proto import WAProto_pb2 as proto

        key = timestamp or str(int(time.time()))
        action = proto.SyncActionValue()
        quick_reply = action.quickReplyAction
        quick_reply.count = 0
        quick_reply.deleted = False
        quick_reply.message = message
        quick_reply.shortcut = shortcut
        await self._send_app_state_patch("regular", ["quick_reply", key], action, api_version=2)
        return key

    async def remove_quick_reply(self, timestamp: str) -> None:
        from .proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        quick_reply = action.quickReplyAction
        quick_reply.count = 0
        quick_reply.deleted = True
        quick_reply.keywords.clear()
        quick_reply.message = ""
        quick_reply.shortcut = ""
        await self._send_app_state_patch(
            "regular", ["quick_reply", timestamp], action, api_version=2
        )

    async def update_label(
        self,
        label_id: str,
        *,
        name: str = "",
        color: int,
        predefined_id: int | None = None,
        deleted: bool = False,
    ) -> None:
        """Create/update a label, or mark it deleted."""
        from .proto import WAProto_pb2 as proto

        if not label_id or (not deleted and not name):
            raise ValueError("label_id and a non-empty name are required unless deleting")
        action = proto.SyncActionValue()
        edit = action.labelEditAction
        edit.name = name
        edit.color = color
        edit.deleted = deleted
        if predefined_id is not None:
            edit.predefinedId = predefined_id
        await self._send_app_state_patch("regular", ["label_edit", label_id], action, api_version=3)

    async def set_chat_label(self, jid: str, label_id: str, *, labeled: bool = True) -> None:
        """Add or remove a label association for a chat."""
        from .proto import WAProto_pb2 as proto

        if not label_id:
            raise ValueError("label_id is required")
        action = proto.SyncActionValue()
        action.labelAssociationAction.labeled = labeled
        await self._send_app_state_patch(
            "regular",
            ["label_jid", label_id, jid_normalized_user(jid) or jid],
            action,
            api_version=3,
        )

    async def set_message_label(
        self, jid: str, message_id: str, label_id: str, *, labeled: bool = True
    ) -> None:
        """Add or remove a label association for a message."""
        from .proto import WAProto_pb2 as proto

        if not label_id or not message_id:
            raise ValueError("label_id and message_id are required")
        action = proto.SyncActionValue()
        action.labelAssociationAction.labeled = labeled
        await self._send_app_state_patch(
            "regular",
            ["label_message", label_id, jid_normalized_user(jid) or jid, message_id, "0", "0"],
            action,
            api_version=3,
        )

    async def _wmex_query(self, variables: Mapping[str, Any], query_id: str, data_path: str) -> Any:
        response = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"type": "get", "to": S_WHATSAPP_NET, "xmlns": "w:mex"},
                content=[
                    BinaryNode(
                        tag="query",
                        attrs={"query_id": query_id},
                        content=json.dumps({"variables": variables}, separators=(",", ":")).encode(
                            "utf-8"
                        ),
                    )
                ],
            )
        )
        result = _node_child(response, "result")
        if not result or not isinstance(result.content, (bytes, bytearray, memoryview)):
            raise TransportError("WhatsApp returned an invalid w:mex response")
        payload = json.loads(bytes(result.content).decode("utf-8"))
        errors = payload.get("errors") if isinstance(payload, dict) else None
        if errors:
            detail = "; ".join(
                str(item.get("message", "unknown error"))
                for item in errors
                if isinstance(item, dict)
            )
            raise TransportError(f"WhatsApp w:mex query failed: {detail or 'server error'}")
        data = payload.get("data", {}) if isinstance(payload, dict) else {}
        for key in data_path.split("."):
            if not isinstance(data, dict) or key not in data:
                raise TransportError(f"WhatsApp w:mex response omitted {data_path}")
            data = data[key]
        return data

    async def newsletter_metadata(
        self, key: str, *, lookup_type: Literal["jid", "invite"] = "jid"
    ) -> NewsletterMetadata | None:
        """Fetch newsletter metadata by newsletter JID or invite code."""
        result = await self._wmex_query(
            {
                "fetch_creation_time": True,
                "fetch_full_image": True,
                "fetch_viewer_metadata": True,
                "input": {"key": key, "type": lookup_type.upper()},
            },
            "6563316087068696",
            "xwa2_newsletter",
        )
        return _newsletter_metadata_from_payload(result)

    async def newsletter_create(
        self, name: str, description: str | None = None
    ) -> NewsletterMetadata:
        """Create a newsletter and return WhatsApp's metadata payload."""
        result = await self._wmex_query(
            {"input": {"name": name, "description": description}},
            "8823471724422422",
            "xwa2_newsletter_create",
        )
        metadata = _newsletter_metadata_from_payload(result)
        if metadata is None:
            raise TransportError("WhatsApp returned invalid newsletter metadata")
        return metadata

    async def newsletter_subscribers(self, jid: str) -> int:
        result = await self._wmex_query(
            {"newsletter_id": jid}, "9783111038412085", "xwa2_newsletter_subscribers"
        )
        if not isinstance(result, dict):
            raise TransportError("WhatsApp returned invalid newsletter subscriber count")
        subscribers = result.get("subscribers")
        if not isinstance(subscribers, int):
            raise TransportError("WhatsApp returned invalid newsletter subscriber count")
        return subscribers

    async def newsletter_admin_count(self, jid: str) -> int:
        result = await self._wmex_query(
            {"newsletter_id": jid}, "7130823597031706", "xwa2_newsletter_admin"
        )
        if not isinstance(result, dict):
            raise TransportError("WhatsApp returned invalid newsletter admin count")
        admin_count = result.get("admin_count")
        if not isinstance(admin_count, int):
            raise TransportError("WhatsApp returned invalid newsletter admin count")
        return admin_count

    async def newsletter_follow(self, jid: str) -> Any:
        return await self._wmex_query(
            {"newsletter_id": jid}, "24404358912487870", "xwa2_newsletter_follow"
        )

    async def newsletter_unfollow(self, jid: str) -> Any:
        return await self._wmex_query(
            {"newsletter_id": jid}, "9767147403369991", "xwa2_newsletter_unfollow"
        )

    async def newsletter_mute(self, jid: str) -> Any:
        return await self._wmex_query(
            {"newsletter_id": jid}, "29766401636284406", "xwa2_newsletter_mute_v2"
        )

    async def newsletter_unmute(self, jid: str) -> Any:
        return await self._wmex_query(
            {"newsletter_id": jid}, "9864994326891137", "xwa2_newsletter_unmute_v2"
        )

    async def newsletter_update(self, jid: str, **updates: str) -> Any:
        """Update newsletter name, description, or base64-encoded picture data."""
        if not updates or set(updates) - {"name", "description", "picture"}:
            raise ValueError("updates may contain only name, description, and picture")
        if any(not isinstance(value, str) for value in updates.values()):
            raise TypeError("newsletter update values must be strings")
        return await self._wmex_query(
            {"newsletter_id": jid, "updates": {**updates, "settings": None}},
            "24250201037901610",
            "xwa2_newsletter_update",
        )

    async def newsletter_update_picture(self, jid: str, image: bytes | Path) -> Any:
        """Set a newsletter picture from image bytes or a path to prepared image data."""
        if isinstance(image, Path):
            image = await asyncio.to_thread(image.expanduser().read_bytes)
        if not isinstance(image, (bytes, bytearray, memoryview)):
            raise TypeError("image must be bytes or pathlib.Path")
        if not image:
            raise ValueError("image must not be empty")
        return await self.newsletter_update(
            jid, picture=base64.b64encode(bytes(image)).decode("ascii")
        )

    async def newsletter_remove_picture(self, jid: str) -> Any:
        """Remove the newsletter picture."""
        return await self.newsletter_update(jid, picture="")

    async def newsletter_change_owner(self, jid: str, new_owner_jid: str) -> Any:
        return await self._wmex_query(
            {"newsletter_id": jid, "user_id": new_owner_jid},
            "7341777602580933",
            "xwa2_newsletter_change_owner",
        )

    async def newsletter_demote(self, jid: str, user_jid: str) -> Any:
        return await self._wmex_query(
            {"newsletter_id": jid, "user_id": user_jid},
            "6551828931592903",
            "xwa2_newsletter_demote",
        )

    async def newsletter_delete(self, jid: str) -> Any:
        return await self._wmex_query(
            {"newsletter_id": jid}, "30062808666639665", "xwa2_newsletter_delete_v2"
        )

    async def newsletter_fetch_messages(
        self, jid: str, *, count: int = 20, since: int | None = None, after: int | None = None
    ) -> BinaryNode:
        """Fetch newsletter message updates as the original binary response node."""
        if count < 1:
            raise ValueError("count must be positive")
        attrs = {"count": str(count)}
        if since is not None:
            attrs["since"] = str(since)
        if after:
            attrs["after"] = str(after)
        return await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"type": "get", "xmlns": "newsletter", "to": jid},
                content=[BinaryNode(tag="message_updates", attrs=attrs)],
            )
        )

    async def subscribe_newsletter_updates(self, jid: str) -> str | None:
        """Subscribe to live newsletter updates and return the server duration."""
        response = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"type": "set", "xmlns": "newsletter", "to": jid},
                content=[BinaryNode(tag="live_updates", attrs={})],
            )
        )
        node = _node_child(response, "live_updates")
        return node.attrs.get("duration") if node else None

    async def newsletter_react_message(
        self, jid: str, server_id: str, reaction: str | None = None
    ) -> None:
        """React to a newsletter post, or remove the current reaction when reaction is None."""
        attrs = {"to": jid, "type": "reaction", "server_id": server_id}
        if reaction is None:
            attrs["edit"] = "7"
        await self.socket.query(
            BinaryNode(
                tag="message",
                attrs=attrs,
                content=[BinaryNode(tag="reaction", attrs={"code": reaction} if reaction else {})],
            )
        )

    async def get_business_profile(self, jid: str) -> dict[str, Any] | None:
        """Fetch a business profile; fields are returned as a plain Python mapping."""
        response = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": "s.whatsapp.net", "xmlns": "w:biz", "type": "get"},
                content=[
                    BinaryNode(
                        tag="business_profile",
                        attrs={"v": "244"},
                        content=[BinaryNode(tag="profile", attrs={"jid": jid})],
                    )
                ],
            )
        )
        profile = _node_child(_node_child(response, "business_profile"), "profile")
        if profile is None:
            return None
        values: dict[str, Any] = dict(profile.attrs)
        for name in ("address", "description", "email", "website", "categories", "business_hours"):
            node = _node_child(profile, name)
            if node is None:
                continue
            if name == "categories":
                values[name] = [self._node_text(item) for item in _node_children(node, "category")]
            elif name == "business_hours":
                values[name] = [
                    dict(item.attrs) for item in _node_children(node, "business_hours_config")
                ]
                values["business_hours_timezone"] = node.attrs.get("timezone")
            else:
                values[name] = self._node_text(node)
        return values

    async def update_business_profile(
        self,
        *,
        address: str | None = None,
        email: str | None = None,
        description: str | None = None,
        websites: list[str] | None = None,
    ) -> BinaryNode:
        """Update basic business profile fields; omitted fields remain unchanged."""
        content = [
            BinaryNode(tag=key, attrs={}, content=value)
            for key, value in (("address", address), ("email", email), ("description", description))
            if value is not None
        ]
        content.extend(BinaryNode(tag="website", attrs={}, content=url) for url in websites or [])
        return await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": S_WHATSAPP_NET, "type": "set", "xmlns": "w:biz"},
                content=[
                    BinaryNode(
                        tag="business_profile",
                        attrs={"v": "3", "mutation_type": "delta"},
                        content=content,
                    )
                ],
            )
        )

    async def get_catalog(
        self, jid: str | None = None, *, limit: int = 10, cursor: str | None = None
    ) -> BinaryNode:
        """Fetch raw catalog response from WhatsApp Business."""
        if limit < 1:
            raise ValueError("limit must be positive")
        if jid is None:
            me = self.socket.auth.creds.me
            if not me:
                raise RuntimeError("not authenticated")
            jid = me.id
        query_content = [
            BinaryNode(tag="limit", attrs={}, content=str(limit)),
            BinaryNode(tag="width", attrs={}, content="100"),
            BinaryNode(tag="height", attrs={}, content="100"),
        ]
        if cursor:
            query_content.append(BinaryNode(tag="after", attrs={}, content=cursor))
        return await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": S_WHATSAPP_NET, "type": "get", "xmlns": "w:biz:catalog"},
                content=[
                    BinaryNode(
                        tag="product_catalog",
                        attrs={"jid": jid_normalized_user(jid), "allow_shop_source": "true"},
                        content=query_content,
                    )
                ],
            )
        )

    async def get_collections(self, jid: str | None = None, *, limit: int = 51) -> BinaryNode:
        """Fetch raw Business catalog collections response."""
        if limit < 1:
            raise ValueError("limit must be positive")
        if jid is None:
            me = self.socket.auth.creds.me
            if not me:
                raise RuntimeError("not authenticated")
            jid = me.id
        return await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={
                    "to": S_WHATSAPP_NET,
                    "type": "get",
                    "xmlns": "w:biz:catalog",
                    "smax_id": "35",
                },
                content=[
                    BinaryNode(
                        tag="collections",
                        attrs={"biz_jid": jid_normalized_user(jid)},
                        content=[
                            BinaryNode(tag="collection_limit", attrs={}, content=str(limit)),
                            BinaryNode(tag="item_limit", attrs={}, content=str(limit)),
                            BinaryNode(tag="width", attrs={}, content="100"),
                            BinaryNode(tag="height", attrs={}, content="100"),
                        ],
                    )
                ],
            )
        )

    async def get_order_details(self, order_id: str, token_base64: str) -> BinaryNode:
        """Fetch raw Business order details response."""
        if not order_id or not token_base64:
            raise ValueError("order_id and token_base64 are required")
        return await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={
                    "to": S_WHATSAPP_NET,
                    "type": "get",
                    "xmlns": "fb:thrift_iq",
                    "smax_id": "5",
                },
                content=[
                    BinaryNode(
                        tag="order",
                        attrs={"op": "get", "id": order_id},
                        content=[
                            BinaryNode(
                                tag="image_dimensions",
                                attrs={},
                                content=[
                                    BinaryNode(tag="width", attrs={}, content="100"),
                                    BinaryNode(tag="height", attrs={}, content="100"),
                                ],
                            ),
                            BinaryNode(tag="token", attrs={}, content=token_base64),
                        ],
                    )
                ],
            )
        )

    async def delete_products(self, product_ids: list[str]) -> int:
        """Delete Business catalog products and return the server's deleted count."""
        if not product_ids or any(not product_id for product_id in product_ids):
            raise ValueError("product_ids must contain at least one non-empty ID")
        response = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": S_WHATSAPP_NET, "type": "set", "xmlns": "w:biz:catalog"},
                content=[
                    BinaryNode(
                        tag="product_catalog_delete",
                        attrs={"v": "1"},
                        content=[
                            BinaryNode(
                                tag="product",
                                attrs={},
                                content=[
                                    BinaryNode(tag="id", attrs={}, content=product_id.encode())
                                ],
                            )
                            for product_id in product_ids
                        ],
                    )
                ],
            )
        )
        node = _node_child(response, "product_catalog_delete")
        try:
            return int(node.attrs.get("deleted_count", "0")) if node else 0
        except ValueError as exc:
            raise TransportError("WhatsApp returned an invalid deleted product count") from exc

    @staticmethod
    def _node_text(node: BinaryNode) -> str | None:
        if isinstance(node.content, str):
            return node.content
        if isinstance(node.content, (bytes, bytearray, memoryview)):
            return bytes(node.content).decode("utf-8", errors="replace")
        return None

    async def create_call_link(
        self,
        media: Literal["audio", "video"],
        *,
        start_time: int | None = None,
        timeout_s: float = 60.0,
    ) -> str | None:
        """Create a WhatsApp call link and return its link token."""
        return await self.socket.create_call_link(media, start_time=start_time, timeout_s=timeout_s)

    async def reject_call(
        self,
        call_id: str | BinaryNode,
        call_from: str | None = None,
        *,
        call_creator: str | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        """Reject an incoming ``stanza.call`` offer node or its call identifiers."""
        await self.socket.reject_call(
            call_id,
            call_from,
            call_creator=call_creator,
            timeout_s=timeout_s,
        )

    async def profile_picture_url(
        self,
        jid: str,
        *,
        picture_type: Literal["preview", "image"] = "preview",
        timeout_s: float = 20.0,
        update_store: bool = True,
    ) -> str | None:
        """
        Fetch the profile picture URL for a user/group (if set).

        Mirrors Baileys' `profilePictureUrl(jid, type)`.
        """

        target = jid_normalized_user(jid) or jid
        if not target:
            raise ValueError("jid is required")

        picture_content: list[BinaryNode] = []

        me = self.socket.auth.creds.me
        is_self = bool(
            me
            and (
                target == jid_normalized_user(me.id) or target == jid_normalized_user(me.lid or "")
            )
        )

        async def _lookup_tc_token(j: str) -> tuple[bytes, str] | None:
            try:
                res = await self.socket.auth.keys.get("tctoken", [j])
            except Exception:
                return None
            raw = res.get(j)
            if isinstance(raw, dict):
                tok = raw.get("token")
                timestamp = raw.get("timestamp")
                if isinstance(tok, (bytes, bytearray, memoryview)) and timestamp is not None:
                    return bytes(tok), str(timestamp)
            return None

        token_data = None if is_self else await _lookup_tc_token(target)
        if token_data is None and not is_self:
            alt = self._jid_alt.get(target)
            if alt:
                token_data = await _lookup_tc_token(alt)
        if token_data is not None:
            token, timestamp = token_data
            picture_content.append(BinaryNode(tag="tctoken", attrs={"t": timestamp}, content=token))

        res = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={
                    "target": target,
                    "to": S_WHATSAPP_NET,
                    "type": "get",
                    "xmlns": "w:profile:picture",
                },
                content=[
                    BinaryNode(
                        tag="picture",
                        attrs={"type": picture_type, "query": "url"},
                        content=picture_content or None,
                    )
                ],
            ),
            timeout_s=timeout_s,
        )

        pic_node: BinaryNode | None = None
        if isinstance(res.content, list):
            for c in res.content:
                if isinstance(c, BinaryNode) and c.tag == "picture":
                    pic_node = c
                    break
        url = pic_node.attrs.get("url") if pic_node else None

        if update_store and url and self._is_user_like_jid(target):
            self._upsert_contact_info(target, img_url=url)

        return url

    async def send_message(
        self,
        jid: str,
        content: str | MessageContent,
        send_options: SendOptions | None = None,
        **kw_send_options: Unpack[SendOptions],
    ) -> str:
        """Build and send a message through one Baileys-style entry point.

        Examples: ``send_message(jid, "hello")`` or
        ``send_message(jid, {"image": data, "caption": "..."})``. The payload
        accepts one of the exported ``MessageContent`` variants; send options are
        annotated by ``SendOptions``. Pass ``quoted=message`` to send a reply.
        Returns the generated message ID.
        """
        if isinstance(content, str):
            content_map: dict[str, Any] = {"text": content}
        elif isinstance(content, Mapping):
            content_map = dict(content)
        else:
            raise TypeError("content must be text or a message mapping")
        if any(not isinstance(key, str) for key in content_map):
            raise TypeError("message mapping keys must be strings")

        kinds = (
            "text",
            "reaction",
            "edit",
            "delete",
            "pin",
            "poll",
            "event",
            "event_invite",
            "product",
            "buttons",
            "list",
            "native_flow",
            "template_buttons",
            "interactive",
            "carousel",
            "rich_html",
            "rich_response",
            "raw_message",
            "image",
            "audio",
            "voice_note",
            "video",
            "document",
            "sticker",
            "sticker_audio",
            "location",
            "contact",
            "contacts",
        )
        selected = [kind for kind in kinds if kind in content_map]
        if len(selected) != 1:
            raise ValueError("content must contain exactly one message type")
        kind = selected[0]
        if kind in {"rich_html", "rich_response"}:
            warnings.warn(
                f"{kind} uses an internal WhatsApp Rich Response format and may not work "
                "on some devices or WhatsApp versions.",
                UserWarning,
                stacklevel=2,
            )
        value = content_map[kind]
        options = {key: content_map[key] for key in set(content_map) - {kind}}
        options.update(send_options or {})
        if kw_send_options:
            options.update(kw_send_options)

        common = {
            "quoted": options.pop("quoted", None),
            "fanout": options.pop("fanout", True),
            "include_phash": options.pop("include_phash", False),
            "wait_ack": options.pop("wait_ack", False),
            "timeout_s": options.pop("timeout_s", 15.0),
        }
        status_jid_list = options.pop("status_jid_list", None)
        if jid == STATUS_JID:
            if (
                not isinstance(status_jid_list, list)
                or not status_jid_list
                or not all(
                    isinstance(item, str) and self._is_user_like_jid(item)
                    for item in status_jid_list
                )
            ):
                raise ValueError(
                    "status_jid_list must contain at least one user JID for Status posts"
                )
            if kind not in {"text", "image", "audio", "voice_note", "video"}:
                raise ValueError("Status supports text, image, audio, voice_note, and video")
            common["status_jid_list"] = list(dict.fromkeys(status_jid_list))
        elif status_jid_list is not None:
            raise ValueError("status_jid_list is only valid for status@broadcast")
        allowed: dict[str, set[str]] = {
            "text": {"mentions", "mention_all"},
            "reaction": set(),
            "edit": set(),
            "delete": set(),
            "pin": {"type", "time"},
            "poll": set(),
            "event": set(),
            "event_invite": set(),
            "product": {"mimetype", "upload_timeout_s"},
            "buttons": set(),
            "list": set(),
            "native_flow": set(),
            "template_buttons": set(),
            "interactive": set(),
            "carousel": set(),
            "rich_html": set(),
            "rich_response": set(),
            "raw_message": set(),
            "image": {
                "caption",
                "mimetype",
                "upload_timeout_s",
                "mentions",
                "mention_all",
                "view_once",
            },
            "audio": {
                "mimetype",
                "seconds",
                "upload_timeout_s",
                "ptt",
                "mentions",
                "mention_all",
                "view_once",
            },
            "voice_note": {
                "mimetype",
                "seconds",
                "waveform",
                "upload_timeout_s",
                "mentions",
                "mention_all",
                "view_once",
            },
            "video": {
                "caption",
                "mimetype",
                "seconds",
                "gif_playback",
                "width",
                "height",
                "jpeg_thumbnail",
                "upload_timeout_s",
                "mentions",
                "mention_all",
                "view_once",
            },
            "document": {
                "caption",
                "mimetype",
                "filename",
                "title",
                "page_count",
                "upload_timeout_s",
            },
            "sticker": {
                "mimetype",
                "is_animated",
                "width",
                "height",
                "png_thumbnail",
                "upload_timeout_s",
            },
            "sticker_audio": {"upload_timeout_s"},
            "location": {"latitude", "longitude", "name", "address", "comment"},
            "contact": {"display_name", "vcard"},
            "contacts": {"display_name"},
        }
        unknown = set(options) - allowed[kind]
        if unknown:
            raise TypeError(f"unsupported {kind} options: {', '.join(sorted(unknown))}")

        mentions = options.get("mentions", [])
        if not isinstance(mentions, list) or not all(
            isinstance(jid, str) and jid for jid in mentions
        ):
            raise TypeError("mentions must be a list of non-empty JIDs")
        view_once = options.get("view_once", False)
        if not isinstance(view_once, bool):
            raise TypeError("view_once must be a bool")
        mention_all = options.get("mention_all", False)
        if not isinstance(mention_all, bool):
            raise TypeError("mention_all must be a bool")
        if mention_all:
            if not jid.endswith("@g.us"):
                raise ValueError("mention_all is only supported in groups")
            metadata = await self.socket.group_metadata(jid)
            me = self.socket.auth.creds.me
            own_jids = (
                {
                    normalized
                    for value in (me.id, me.lid or "")
                    if me and (normalized := jid_normalized_user(value))
                }
                if me
                else set()
            )
            own_jids.update(
                alternate for own in tuple(own_jids) if (alternate := self._jid_alt.get(own))
            )
            participants = [
                participant
                for participant in metadata.participants
                if (jid_normalized_user(participant.id) or participant.id) not in own_jids
            ]
            mentions = list(dict.fromkeys([*mentions, *(p.id for p in participants)]))
            labels = [
                "@" + (p.phone_number or p.id).split("@", 1)[0].split(":", 1)[0]
                for p in participants
            ]
            if kind == "text" and isinstance(value, str):
                value = " ".join([value, *labels])
            elif "caption" in options:
                options["caption"] = " ".join([str(options["caption"]), *labels]).strip()
        options.pop("mention_all", None)

        if kind == "event":
            if not jid.endswith("@g.us"):
                raise ValueError("event messages are only supported in groups")
            if not isinstance(value, Mapping):
                raise TypeError("event content must be a mapping")
            name = value.get("name")
            start_time = value.get("start_time")
            end_time = value.get("end_time")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("event requires a non-empty name")
            if not isinstance(start_time, int) or isinstance(start_time, bool) or start_time <= 0:
                raise ValueError("event start_time must be a positive Unix timestamp in seconds")
            if end_time is not None and (
                not isinstance(end_time, int)
                or isinstance(end_time, bool)
                or end_time <= start_time
            ):
                raise ValueError("event end_time must be later than start_time")
            from .proto import WAProto_pb2 as proto

            message = proto.Message()
            _populate_proto_message(message.eventMessage, value)
            message.messageContextInfo.messageSecret = secrets.token_bytes(32)
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **common
            )

        if kind == "event_invite":
            if not isinstance(value, Mapping):
                raise TypeError("event_invite content must be a mapping")
            event_id = value.get("event_id")
            event_title = value.get("event_title")
            start_time = value.get("start_time")
            if not isinstance(event_id, str) or not event_id.strip():
                raise ValueError("event_invite requires a server-generated event_id")
            if not isinstance(event_title, str) or not event_title.strip():
                raise ValueError("event_invite requires a non-empty event_title")
            if not isinstance(start_time, int) or isinstance(start_time, bool) or start_time <= 0:
                raise ValueError(
                    "event_invite start_time must be a positive Unix timestamp in seconds"
                )
            end_time = value.get("end_time")
            if end_time is not None and (
                not isinstance(end_time, int)
                or isinstance(end_time, bool)
                or end_time <= start_time
            ):
                raise ValueError("event_invite end_time must be later than start_time")
            from .proto import WAProto_pb2 as proto

            message = proto.Message()
            _populate_proto_message(message.eventInviteMessage, value)
            message.messageContextInfo.messageSecret = secrets.token_bytes(32)
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **common
            )

        if kind == "product":
            if not isinstance(value, Mapping) or not isinstance(value.get("product"), Mapping):
                raise TypeError("product content requires a product mapping")
            unknown_product_fields = set(value) - {
                "product",
                "business_owner_jid",
                "catalog",
                "body",
                "footer",
            }
            if unknown_product_fields:
                raise TypeError(
                    f"unsupported product fields: {', '.join(sorted(unknown_product_fields))}"
                )
            product_values = dict(value["product"])
            image = product_values.pop("product_image", None)
            owner_jid = value.get("business_owner_jid")
            if not isinstance(owner_jid, str) or not self._is_user_like_jid(owner_jid):
                raise ValueError("product requires a business_owner_jid")
            required_product_fields = {
                "product_id": str,
                "title": str,
                "currency_code": str,
                "price_amount1000": int,
            }
            for field_name, field_type in required_product_fields.items():
                field_value = product_values.get(field_name)
                if not isinstance(field_value, field_type) or isinstance(field_value, bool):
                    raise ValueError(f"product requires a valid {field_name}")
                if isinstance(field_value, str) and not field_value.strip():
                    raise ValueError(f"product requires a non-empty {field_name}")
            if product_values["price_amount1000"] < 0:
                raise ValueError("product price_amount1000 must not be negative")
            product_values.setdefault("product_image_count", 1)
            if not isinstance(image, (bytes, bytearray, memoryview, Path)):
                raise TypeError("product.product_image must be bytes or pathlib.Path")
            mimetype = options.get("mimetype")
            if mimetype is not None and (not isinstance(mimetype, str) or not mimetype):
                raise ValueError("product mimetype must be a non-empty string")
            upload_timeout_s = options.get("upload_timeout_s", 30.0)
            if (
                not isinstance(upload_timeout_s, (int, float))
                or isinstance(upload_timeout_s, bool)
                or upload_timeout_s <= 0
            ):
                raise ValueError("product upload_timeout_s must be positive")
            catalog = value.get("catalog")
            if catalog is not None and not isinstance(catalog, Mapping):
                raise TypeError("product catalog must be a mapping")
            for field_name in ("body", "footer"):
                if not isinstance(value.get(field_name, ""), str):
                    raise TypeError(f"product {field_name} must be a string")
            from .proto import WAProto_pb2 as proto

            message = proto.Message()
            product_message = message.productMessage
            _populate_proto_message(product_message.product, product_values)
            if catalog is not None:
                _populate_proto_message(product_message.catalog, catalog)
            if isinstance(image, Path):
                path = image.expanduser()
                options["mimetype"] = mimetype or mimetypes.guess_type(str(path))[0] or "image/jpeg"
                image = await asyncio.to_thread(path.read_bytes)
            else:
                options["mimetype"] = mimetype or "image/jpeg"
            image_bytes = bytes(image)
            encrypted = encrypt_media_bytes(image_bytes, media_type="image")
            uploaded = await self._upload_encrypted_media(
                media_type="image", enc=encrypted, timeout_s=upload_timeout_s
            )

            image_message = product_message.product.productImage
            image_message.url = uploaded.media_url
            image_message.directPath = uploaded.direct_path
            image_message.mediaKey = encrypted.media_key
            image_message.fileSha256 = encrypted.file_sha256
            image_message.fileEncSha256 = encrypted.file_enc_sha256
            image_message.fileLength = encrypted.file_length
            image_message.mimetype = options.get("mimetype", "image/jpeg")
            image_message.mediaKeyTimestamp = int(time.time())
            product_message.businessOwnerJid = jid_normalized_user(owner_jid) or owner_jid
            for field_name in ("body", "footer"):
                field_value = value.get(field_name, "")
                setattr(product_message, field_name, field_value)
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **common
            )

        if kind == "raw_message":
            if not isinstance(value, WAProtoMessage):
                raise TypeError("raw_message content must be a WAProto Message")
            return await self._send_proto_message(
                jid, value, stanza_type="text", enc_extra_attrs=None, **common
            )
        if kind == "text":
            if not isinstance(value, str):
                raise TypeError("text content must be a string")
            return await self._send_text_payload(jid, value, mentions=mentions, **common)
        if kind in {"reaction", "edit", "delete"}:
            from .proto import WAProto_pb2 as proto

            if kind in {"reaction", "edit"}:
                if not isinstance(value, Mapping) or not isinstance(value.get("key"), WAMessageKey):
                    raise TypeError(f"{kind} content requires a WAMessageKey")
                target = value["key"]
            else:
                if not isinstance(value, WAMessageKey):
                    raise TypeError("delete content must be a WAMessageKey")
                target = value

            message = proto.Message()
            if kind == "reaction":
                message.reactionMessage.key.CopyFrom(_proto_message_key(proto, target))
                message.reactionMessage.text = str(value.get("text", ""))
                message.reactionMessage.senderTimestampMs = int(time.time() * 1000)
            else:
                message.protocolMessage.key.CopyFrom(_proto_message_key(proto, target))
                message.protocolMessage.type = (
                    proto.Message.ProtocolMessage.Type.MESSAGE_EDIT
                    if kind == "edit"
                    else proto.Message.ProtocolMessage.Type.REVOKE
                )
                if kind == "edit":
                    message.protocolMessage.editedMessage.conversation = str(value.get("text", ""))
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **common
            )
        if kind == "pin":
            if not isinstance(value, WAMessageKey):
                raise TypeError("pin content must be a WAMessageKey")
            pin_type = options.get("type")
            pin_time = options.get("time", 86400)
            if isinstance(pin_type, bool) or pin_type not in (1, 2):
                raise ValueError("pin type must be 1 (pin) or 2 (unpin)")
            if pin_type == 1 and pin_time not in (86400, 604800, 2592000):
                raise ValueError("pin time must be 86400, 604800, or 2592000 seconds")
            from .proto import WAProto_pb2 as proto

            message = proto.Message()
            message.pinInChatMessage.key.CopyFrom(_proto_message_key(proto, value))
            message.pinInChatMessage.type = pin_type
            message.pinInChatMessage.senderTimestampMs = int(time.time() * 1000)
            message.messageContextInfo.messageAddOnDurationInSecs = pin_time if pin_type == 1 else 0
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **common
            )
        if kind == "poll":
            if not isinstance(value, Mapping):
                raise TypeError("poll content must be a mapping")
            name = value.get("name")
            choices = value.get("options")
            selectable = value.get("selectable_count", 0)
            if (
                not isinstance(name, str)
                or not name
                or not isinstance(choices, list)
                or not all(isinstance(choice, str) and choice for choice in choices)
            ):
                raise ValueError("poll requires a name and non-empty string options")
            if len(choices) < 2 or len(set(choices)) != len(choices):
                raise ValueError("poll options must contain at least two unique choices")
            if (
                not isinstance(selectable, int)
                or isinstance(selectable, bool)
                or not 0 <= selectable <= len(choices)
            ):
                raise ValueError("selectable_count must be between zero and the option count")
            from .proto import WAProto_pb2 as proto

            message = proto.Message()
            message.messageContextInfo.messageSecret = secrets.token_bytes(32)
            field = "pollCreationMessageV3" if selectable == 1 else "pollCreationMessage"
            poll = getattr(message, field)
            poll.name = name
            poll.selectableOptionsCount = selectable
            for choice in choices:
                poll.options.add().optionName = choice
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **common
            )
        if kind in {
            "buttons",
            "list",
            "native_flow",
            "template_buttons",
            "interactive",
            "carousel",
            "rich_html",
            "rich_response",
        }:
            if jid == STATUS_JID:
                raise ValueError(f"{kind} messages are not supported as Status posts")
            if jid.endswith("@newsletter"):
                raise ValueError(f"{kind} messages are not supported in newsletters")
            if not isinstance(value, Mapping):
                raise TypeError(f"{kind} content must be a mapping")
            from .proto import WAProto_pb2 as proto

            message = proto.Message()
            additional_nodes: list[BinaryNode] = []
            # WhatsApp carries these interactive payloads in the text stanza class.
            stanza_type = "text"

            if kind == "buttons":
                body = value.get("text", value.get("body"))
                buttons = value.get("buttons")
                if not isinstance(body, str) or not body:
                    raise ValueError("buttons requires non-empty text")
                if not isinstance(buttons, list) or not 1 <= len(buttons) <= 3:
                    raise ValueError("buttons requires between one and three buttons")
                payload = message.buttonsMessage
                payload.contentText = body
                payload.footerText = str(value.get("footer", ""))
                payload.headerType = proto.Message.ButtonsMessage.HeaderType.TEXT
                payload.text = str(value.get("header", ""))
                for item in buttons:
                    if not isinstance(item, Mapping):
                        raise TypeError("buttons entries must be mappings")
                    label = item.get("text", item.get("label"))
                    button_id = item.get("id")
                    if (
                        not isinstance(label, str)
                        or not label
                        or not isinstance(button_id, str)
                        or not button_id
                    ):
                        raise ValueError("each button requires non-empty text and id")
                    button = payload.buttons.add()
                    button.buttonId = button_id
                    button.buttonText.displayText = label
                    button.type = proto.Message.ButtonsMessage.Button.Type.RESPONSE
                additional_nodes.append(_native_flow_biz_node())
            elif kind == "list":
                sections = value.get("sections")
                if not isinstance(value.get("description"), str):
                    raise ValueError("list requires a description")
                if not isinstance(value.get("button_text"), str) or not value["button_text"]:
                    raise ValueError("list requires button_text")
                if not isinstance(sections, list) or not sections:
                    raise ValueError("list requires at least one section")
                _populate_proto_message(
                    message.listMessage,
                    {
                        "title": value.get("title", ""),
                        "description": value["description"],
                        "button_text": value["button_text"],
                        "footer_text": value.get("footer", ""),
                        "list_type": "SINGLE_SELECT",
                        "sections": sections,
                    },
                )
                additional_nodes.append(_list_biz_node())
            elif kind == "native_flow":
                buttons = value.get("buttons")
                body = value.get("text", value.get("body"))
                if not isinstance(body, str) or not body:
                    raise ValueError("native_flow requires non-empty text")
                if not isinstance(buttons, list) or not buttons:
                    raise ValueError("native_flow requires at least one button")
                interactive = message.interactiveMessage
                interactive.body.text = body
                if value.get("header"):
                    interactive.header.title = str(value["header"])
                if value.get("footer"):
                    interactive.footer.text = str(value["footer"])
                flow = interactive.nativeFlowMessage
                flow.messageVersion = 1
                for item in buttons:
                    if not isinstance(item, Mapping):
                        raise TypeError("native_flow buttons must be mappings")
                    name, params = _native_flow_button(item)
                    native_button = flow.buttons.add()
                    native_button.name = name
                    native_button.buttonParamsJson = params
                additional_nodes.append(_native_flow_biz_node())
            elif kind == "template_buttons":
                buttons = value.get("buttons")
                body = value.get("text", value.get("body"))
                if not isinstance(body, str) or not body:
                    raise ValueError("template_buttons requires non-empty text")
                if not isinstance(buttons, list) or not 1 <= len(buttons) <= 3:
                    raise ValueError("template_buttons requires between one and three buttons")
                template = message.templateMessage.hydratedFourRowTemplate
                template.hydratedContentText = body
                template.hydratedTitleText = str(value.get("title", ""))
                template.hydratedFooterText = str(value.get("footer", ""))
                for index, item in enumerate(buttons, start=1):
                    if not isinstance(item, Mapping):
                        raise TypeError("template_buttons entries must be mappings")
                    button_type = item.get("type", "reply")
                    label = item.get("text", item.get("label"))
                    if not isinstance(label, str) or not label:
                        raise ValueError("template button requires non-empty text")
                    button = template.hydratedButtons.add(index=index)
                    if button_type == "reply":
                        reply_id = item.get("id")
                        if not isinstance(reply_id, str) or not reply_id:
                            raise ValueError("reply template button requires id")
                        button.quickReplyButton.displayText = label
                        button.quickReplyButton.id = reply_id
                    elif button_type == "url":
                        button.urlButton.displayText = label
                        button.urlButton.url = str(item.get("url", ""))
                        if not button.urlButton.url:
                            raise ValueError("url template button requires url")
                    elif button_type == "call":
                        button.callButton.displayText = label
                        button.callButton.phoneNumber = str(item.get("phone_number", ""))
                        if not button.callButton.phoneNumber:
                            raise ValueError("call template button requires phone_number")
                    else:
                        raise ValueError("template button type must be reply, url, or call")
            elif kind == "interactive":
                _populate_proto_message(message.interactiveMessage, value)
                if message.interactiveMessage.HasField(
                    "nativeFlowMessage"
                ) or message.interactiveMessage.HasField("carouselMessage"):
                    additional_nodes.append(_native_flow_biz_node())
            elif kind == "carousel":
                body = value.get("body")
                cards = value.get("cards")
                if not isinstance(body, str) or not body:
                    raise ValueError("carousel requires non-empty body")
                if not isinstance(cards, list) or not 2 <= len(cards) <= 10:
                    raise ValueError("carousel requires between two and ten cards")
                for card in cards:
                    header = card.get("header") if isinstance(card, Mapping) else None
                    if (
                        not isinstance(header, Mapping)
                        or not header.get("has_media_attachment")
                        or not (header.get("image_message") or header.get("video_message"))
                    ):
                        raise ValueError("each carousel card requires an image or video header")
                interactive = message.interactiveMessage
                interactive.header.hasMediaAttachment = False
                interactive.body.text = body
                if value.get("footer"):
                    interactive.footer.text = str(value["footer"])
                _populate_proto_message(interactive.carouselMessage, {"cards": cards})
                additional_nodes.append(_native_flow_biz_node())
            elif kind == "rich_html":
                html = value.get("html")
                if not isinstance(html, str) or not html:
                    raise ValueError("rich_html requires non-empty html")
                if len(html.encode("utf-8")) > 256 * 1024:
                    raise ValueError("rich_html must be at most 256 KiB")
                title = value.get("title", "")
                trusted_sources = value.get("trusted_sources", [])
                force_forwarded = value.get("force_forwarded", False)
                if (
                    not isinstance(title, str)
                    or not isinstance(trusted_sources, list)
                    or not all(isinstance(source, str) for source in trusted_sources)
                    or not isinstance(force_forwarded, bool)
                ):
                    raise TypeError(
                        "rich_html title, trusted_sources, or force_forwarded have invalid types"
                    )
                response_id = str(uuid.uuid4())
                unified_response = {
                    "response_id": response_id,
                    "sections": [
                        {
                            "view_model": {
                                "__typename": "GenAISingleLayoutViewModel",
                                "primitive": {
                                    "__typename": "GenAIaeacdsnwHtmlPrimitive",
                                    "payload": html,
                                    "trusted_sources": trusted_sources,
                                },
                            }
                        }
                    ],
                }
                context = message.messageContextInfo
                context.deviceListMetadataVersion = 2
                context.botMetadata.messageDisclaimerText = title
                context.botMetadata.botResponseId = response_id
                rich = message.botForwardedMessage.message.richResponseMessage
                rich.messageType = 1
                rich.unifiedResponse.data = json.dumps(
                    unified_response, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
                if force_forwarded:
                    rich.contextInfo.isForwarded = True
                    rich.contextInfo.forwardingScore = 1
                if title:
                    submessage = rich.submessages.add()
                    submessage.messageType = 2
                    submessage.messageText = title
            else:
                sections = value.get("sections")
                submessages = value.get("submessages", [])
                title = value.get("title", "")
                force_forwarded = value.get("force_forwarded", False)
                if not isinstance(sections, list) or not sections:
                    raise ValueError("rich_response requires at least one section")
                if (
                    not isinstance(submessages, list)
                    or not isinstance(title, str)
                    or not isinstance(force_forwarded, bool)
                ):
                    raise TypeError(
                        "rich_response submessages, title, or force_forwarded have invalid types"
                    )
                response_id = str(uuid.uuid4())
                context = message.messageContextInfo
                context.deviceListMetadataVersion = 2
                context.botMetadata.messageDisclaimerText = title
                context.botMetadata.botResponseId = response_id
                rich = message.botForwardedMessage.message.richResponseMessage
                rich.messageType = 1
                _populate_proto_message(rich, {"submessages": submessages})
                rich.unifiedResponse.data = json.dumps(
                    {"response_id": response_id, "sections": sections},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                if force_forwarded:
                    rich.contextInfo.isForwarded = True
                    rich.contextInfo.forwardingScore = 1
            return await self._send_proto_message(
                jid,
                message,
                stanza_type=stanza_type,
                enc_extra_attrs=None,
                additional_nodes=additional_nodes,
                **common,
            )
        if kind == "location":
            if not isinstance(value, Mapping):
                raise TypeError("location content must be a mapping")
            options = {**value, **options}
            return await self._send_location_payload(jid, **options, **common)
        if kind == "contact":
            if not isinstance(value, Mapping):
                raise TypeError("contact content must be a mapping")
            options = {**value, **options}
            return await self._send_contact_payload(jid, **options, **common)
        if kind == "contacts":
            return await self._send_contacts_payload(jid, value, **options, **common)

        if kind == "sticker_audio":
            if not isinstance(value, Mapping) or set(value) - {
                "sticker",
                "audio",
                "seconds",
                "waveform",
                "is_animated",
                "width",
                "height",
            }:
                raise TypeError(
                    "sticker_audio requires sticker, audio, seconds, and optional sticker metadata"
                )
            sticker_data = value.get("sticker")
            audio_data = value.get("audio")
            seconds = value.get("seconds")
            if not isinstance(sticker_data, (bytes, bytearray, memoryview, Path)):
                raise TypeError("sticker_audio sticker must be bytes or pathlib.Path")
            if not isinstance(audio_data, (bytes, bytearray, memoryview, Path)):
                raise TypeError("sticker_audio audio must be bytes or pathlib.Path")
            if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds <= 0:
                raise ValueError("sticker_audio seconds must be a positive integer")
            waveform = value.get("waveform")
            if not isinstance(waveform, (bytes, bytearray, memoryview)):
                raise TypeError("sticker_audio requires a 64-byte waveform")
            if len(waveform) != 64 or any(level > 100 for level in waveform):
                raise ValueError("sticker_audio waveform must contain 64 levels from 0 to 100")
            is_animated = value.get("is_animated")
            if is_animated is not None and not isinstance(is_animated, bool):
                raise TypeError("sticker_audio is_animated must be a bool")
            for dimension in ("width", "height"):
                dimension_value = value.get(dimension)
                if dimension_value is not None and (
                    not isinstance(dimension_value, int)
                    or isinstance(dimension_value, bool)
                    or dimension_value <= 0
                ):
                    raise ValueError(f"sticker_audio {dimension} must be a positive integer")
            sticker_data = (
                await asyncio.to_thread(sticker_data.expanduser().read_bytes)
                if isinstance(sticker_data, Path)
                else bytes(sticker_data)
            )
            audio_data = (
                await asyncio.to_thread(audio_data.expanduser().read_bytes)
                if isinstance(audio_data, Path)
                else bytes(audio_data)
            )
            return await self._send_sticker_payload(
                jid,
                sticker_data,
                is_animated=value.get("is_animated"),
                width=value.get("width"),
                height=value.get("height"),
                audio_data=audio_data,
                audio_seconds=seconds,
                waveform=bytes(waveform) if waveform is not None else None,
                upload_timeout_s=options.get("upload_timeout_s", 30.0),
                **common,
            )

        if kind in {
            "image",
            "audio",
            "voice_note",
            "video",
            "document",
            "sticker",
        } and not isinstance(value, (bytes, bytearray, memoryview, Path)):
            raise TypeError(f"{kind} content must be bytes or pathlib.Path")
        ptt = options.get("ptt", False) if kind == "audio" else False
        if not isinstance(ptt, bool):
            raise TypeError("ptt must be a bool")
        media_kind = "voice_note" if ptt else kind
        if isinstance(value, Path):
            guessed_mimetype = mimetypes.guess_type(str(value))[0]
            default_mimetype = {
                "image": "image/jpeg",
                "audio": "audio/mpeg",
                "video": "video/mp4",
                "document": "application/octet-stream",
                "sticker": "image/webp",
            }.get(media_kind, "audio/ogg; codecs=opus")
            if media_kind == "voice_note" and guessed_mimetype == "audio/ogg":
                guessed_mimetype = None
            options.setdefault("mimetype", guessed_mimetype or default_mimetype)
            if kind == "document":
                options.setdefault("filename", value.name)
            value = await asyncio.to_thread(value.expanduser().read_bytes)
        data = bytes(value) if isinstance(value, (bytearray, memoryview)) else value
        if kind == "image":
            return await self._send_image_payload(jid, data, **options, **common)
        if kind == "audio":
            options.pop("ptt", None)
            if ptt:
                return await self._send_voice_note_payload(jid, data, **options, **common)
            return await self._send_audio_payload(jid, data, **options, **common)
        if kind == "voice_note":
            return await self._send_voice_note_payload(jid, data, **options, **common)
        if kind == "video":
            return await self._send_video_payload(jid, data, **options, **common)
        if kind == "document":
            return await self._send_document_payload(jid, data, **options, **common)
        if kind == "sticker":
            return await self._send_sticker_payload(jid, data, **options, **common)
        raise AssertionError("unreachable message type")

    async def fetch_status(
        self,
        *jids: str,
        timeout_s: float = 20.0,
        update_store: bool = True,
    ) -> dict[str, str | None]:
        """
        Fetch profile "about" (status) strings for one or more user JIDs.

        This uses a USync query with the `status` protocol (Baileys' `fetchStatus`).
        Returns a mapping `{jid: status}` where status can be:
        - `None` when unavailable
        - `""` when blocked/hidden (server returns code=401)
        - a non-empty string for the actual "about"
        """

        uniq = [jid_normalized_user(j) or j for j in jids if j]
        uniq = list(dict.fromkeys([j for j in uniq if j and self._is_user_like_jid(j)]))
        if not uniq:
            return {}

        sid = f"status-{int(time.time() * 1000)}"
        iq = BinaryNode(
            tag="iq",
            attrs={"to": S_WHATSAPP_NET, "type": "get", "xmlns": "usync"},
            content=[
                BinaryNode(
                    tag="usync",
                    attrs={
                        "context": "interactive",
                        "mode": "query",
                        "sid": sid,
                        "last": "true",
                        "index": "0",
                    },
                    content=[
                        BinaryNode(
                            tag="query", attrs={}, content=[BinaryNode(tag="status", attrs={})]
                        ),
                        BinaryNode(
                            tag="list",
                            attrs={},
                            content=[
                                BinaryNode(tag="user", attrs={"jid": j}, content=[]) for j in uniq
                            ],
                        ),
                    ],
                )
            ],
        )

        res = await self.socket.query(iq, timeout_s=timeout_s)
        if res.attrs.get("type") != "result" or not isinstance(res.content, list):
            return {}

        # Parse `usync/list/user/status`.
        out: dict[str, str | None] = {}
        usync: BinaryNode | None = None
        for c in res.content:
            if isinstance(c, BinaryNode) and c.tag == "usync":
                usync = c
                break
        if not usync or not isinstance(usync.content, list):
            return {}

        list_node: BinaryNode | None = None
        for c in usync.content:
            if isinstance(c, BinaryNode) and c.tag == "list":
                list_node = c
                break
        if not list_node or not isinstance(list_node.content, list):
            return {}

        for user_node in list_node.content:
            if not isinstance(user_node, BinaryNode) or user_node.tag != "user":
                continue
            jid_ = user_node.attrs.get("jid") or ""
            if not jid_:
                continue
            status_node: BinaryNode | None = None
            if isinstance(user_node.content, list):
                for c in user_node.content:
                    if isinstance(c, BinaryNode) and c.tag == "status":
                        status_node = c
                        break
            if not status_node:
                continue

            raw = status_node.content
            status_text = (
                bytes(raw).decode("utf-8", errors="replace")
                if isinstance(raw, (bytes, bytearray, memoryview))
                else (str(raw) if raw is not None else "")
            )

            if not status_text:
                # `code=401` => blocked/hidden
                code = status_node.attrs.get("code")
                if code and str(code) == "401":
                    status: str | None = ""
                else:
                    status = None
            else:
                status = status_text

            out[jid_] = status
            if update_store:
                self._upsert_contact_info(jid_, status=status)

        return out

    async def set_status(self, status: str, *, timeout_s: float = 20.0) -> None:
        """Set this account's WhatsApp About text."""
        if not isinstance(status, str):
            raise TypeError("status must be a string")
        await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": S_WHATSAPP_NET, "type": "set", "xmlns": "status"},
                content=[BinaryNode(tag="status", attrs={}, content=status.encode("utf-8"))],
            ),
            timeout_s=timeout_s,
        )

    async def send_receipt(
        self,
        jid: str,
        message_id: str,
        *,
        participant: str | None = None,
        receipt_type: Literal["read", "read-self", "played"] = "read",
    ) -> None:
        """Send a delivery/read receipt for one message."""
        if not jid or not message_id:
            raise ValueError("jid and message_id are required")
        attrs = {"to": jid, "id": message_id, "type": receipt_type}
        if receipt_type in {"read", "read-self"}:
            attrs["t"] = str(int(time.time()))
        if participant:
            attrs["participant"] = participant
        await self.socket.send_node(BinaryNode(tag="receipt", attrs=attrs))

    async def read_messages(self, messages: list[WAMessageKey]) -> None:
        """Mark messages as read, including the participant for group messages."""
        for key in messages:
            await self.send_receipt(
                key.remote_jid,
                key.id,
                participant=key.participant,
                receipt_type="read-self",
            )

    async def _send_text_payload(
        self,
        jid: str,
        text: str,
        *,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
        mentions: list[str] | None = None,
        status_jid_list: list[str] | None = None,
    ) -> str:
        """
        Send a text message.

        This encrypts via Signal (MD) and fans out to:
        - the destination JID
        - your primary phone JID (so the phone stays in sync)
        """

        # Import lazily; the generated WAProto module is large.
        from .proto import WAProto_pb2 as proto

        base_msg = proto.Message()
        base_msg.conversation = text
        # WhatsApp Web expects most messages to include a message secret. Baileys
        # sets this for nearly all non-reaction messages.
        base_msg.messageContextInfo.messageSecret = secrets.token_bytes(32)
        return await self._send_proto_message(
            jid,
            base_msg,
            stanza_type="text",
            enc_extra_attrs=None,
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
            mentions=mentions,
            status_jid_list=status_jid_list,
        )

    async def _send_location_payload(
        self,
        jid: str,
        *,
        latitude: float,
        longitude: float,
        name: str | None = None,
        address: str | None = None,
        comment: str | None = None,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
    ) -> str:
        """
        Send a static location.
        """

        from .proto import WAProto_pb2 as proto

        msg = proto.Message()
        msg.locationMessage.degreesLatitude = float(latitude)
        msg.locationMessage.degreesLongitude = float(longitude)
        if name:
            msg.locationMessage.name = name
        if address:
            msg.locationMessage.address = address
        if comment:
            msg.locationMessage.comment = comment
        msg.messageContextInfo.messageSecret = secrets.token_bytes(32)

        return await self._send_proto_message(
            jid,
            msg,
            stanza_type="media",
            enc_extra_attrs={"mediatype": "location"},
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
        )

    async def _send_image_payload(
        self,
        jid: str,
        data: bytes,
        *,
        mimetype: str = "image/jpeg",
        caption: str | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
        upload_timeout_s: float = 30.0,
        mentions: list[str] | None = None,
        view_once: bool = False,
        status_jid_list: list[str] | None = None,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
    ) -> str:
        """
        Upload and send an image message.
        """

        from .proto import WAProto_pb2 as proto

        enc = encrypt_media_bytes(data, media_type="image")
        up = await self._upload_encrypted_media(
            media_type="image", enc=enc, timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        im = msg.imageMessage
        im.url = up.media_url
        im.directPath = up.direct_path
        im.mediaKey = enc.media_key
        im.fileSha256 = enc.file_sha256
        im.fileEncSha256 = enc.file_enc_sha256
        im.fileLength = int(enc.file_length)
        im.mimetype = mimetype
        im.mediaKeyTimestamp = int(time.time())
        if view_once:
            im.viewOnce = True
        if caption:
            im.caption = caption

        msg.messageContextInfo.messageSecret = secrets.token_bytes(32)

        return await self._send_proto_message(
            jid,
            msg,
            stanza_type="media",
            enc_extra_attrs={"mediatype": "image"},
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
            mentions=mentions,
            view_once=view_once,
            status_jid_list=status_jid_list,
        )

    async def _send_voice_note_payload(
        self,
        jid: str,
        data: bytes,
        *,
        mimetype: str = "audio/ogg; codecs=opus",
        seconds: int | None = None,
        waveform: bytes | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
        upload_timeout_s: float = 30.0,
        mentions: list[str] | None = None,
        view_once: bool = False,
        status_jid_list: list[str] | None = None,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
    ) -> str:
        """
        Upload and send a PTT (voice note).
        """

        from .media import probe_ogg_opus_duration_s
        from .proto import WAProto_pb2 as proto

        enc = encrypt_media_bytes(data, media_type="ptt")
        up = await self._upload_encrypted_media(
            media_type="ptt", enc=enc, timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        am = msg.audioMessage
        am.url = up.media_url
        am.directPath = up.direct_path
        am.mediaKey = enc.media_key
        am.fileSha256 = enc.file_sha256
        am.fileEncSha256 = enc.file_enc_sha256
        am.fileLength = int(enc.file_length)
        am.mimetype = mimetype
        am.ptt = True
        am.mediaKeyTimestamp = int(time.time())
        if view_once:
            am.viewOnce = True
        if seconds is None:
            dur = probe_ogg_opus_duration_s(data)
            if dur is not None:
                seconds = max(int(dur + 0.5), 0)
        if seconds is not None:
            am.seconds = int(seconds)
        if waveform is not None:
            am.waveform = bytes(waveform)

        msg.messageContextInfo.messageSecret = secrets.token_bytes(32)

        return await self._send_proto_message(
            jid,
            msg,
            stanza_type="media",
            enc_extra_attrs={"mediatype": "ptt"},
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
            mentions=mentions,
            view_once=view_once,
            status_jid_list=status_jid_list,
        )

    async def _send_audio_payload(
        self,
        jid: str,
        data: bytes,
        *,
        mimetype: str = "audio/mpeg",
        seconds: int | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
        upload_timeout_s: float = 30.0,
        mentions: list[str] | None = None,
        view_once: bool = False,
        status_jid_list: list[str] | None = None,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
    ) -> str:
        """Upload and send a regular audio message (not a voice note)."""
        from .proto import WAProto_pb2 as proto

        enc = encrypt_media_bytes(data, media_type="audio")
        up = await self._upload_encrypted_media(
            media_type="audio", enc=enc, timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        am = msg.audioMessage
        am.url = up.media_url
        am.directPath = up.direct_path
        am.mediaKey = enc.media_key
        am.fileSha256 = enc.file_sha256
        am.fileEncSha256 = enc.file_enc_sha256
        am.fileLength = int(enc.file_length)
        am.mimetype = mimetype
        am.mediaKeyTimestamp = int(time.time())
        if view_once:
            am.viewOnce = True
        if seconds is not None:
            am.seconds = int(seconds)
        msg.messageContextInfo.messageSecret = secrets.token_bytes(32)

        return await self._send_proto_message(
            jid,
            msg,
            stanza_type="media",
            enc_extra_attrs={"mediatype": "audio"},
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
            mentions=mentions,
            view_once=view_once,
            status_jid_list=status_jid_list,
        )

    async def _send_document_payload(
        self,
        jid: str,
        data: bytes,
        *,
        mimetype: str = "application/octet-stream",
        filename: str | None = None,
        title: str | None = None,
        caption: str | None = None,
        page_count: int | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
        upload_timeout_s: float = 30.0,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
    ) -> str:
        """
        Upload and send a document message.
        """

        from .proto import WAProto_pb2 as proto

        enc = encrypt_media_bytes(data, media_type="document")
        up = await self._upload_encrypted_media(
            media_type="document", enc=enc, timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        dm = msg.documentMessage
        dm.url = up.media_url
        dm.directPath = up.direct_path
        dm.mediaKey = enc.media_key
        dm.fileSha256 = enc.file_sha256
        dm.fileEncSha256 = enc.file_enc_sha256
        dm.fileLength = int(enc.file_length)
        dm.mimetype = mimetype
        dm.mediaKeyTimestamp = int(time.time())
        dm.fileName = filename or "file"
        if title:
            dm.title = title
        if caption:
            dm.caption = caption
        if page_count is not None:
            dm.pageCount = int(page_count)

        msg.messageContextInfo.messageSecret = secrets.token_bytes(32)

        return await self._send_proto_message(
            jid,
            msg,
            stanza_type="media",
            enc_extra_attrs={"mediatype": "document"},
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
        )

    async def _send_video_payload(
        self,
        jid: str,
        data: bytes,
        *,
        mimetype: str = "video/mp4",
        caption: str | None = None,
        seconds: int | None = None,
        gif_playback: bool = False,
        width: int | None = None,
        height: int | None = None,
        jpeg_thumbnail: bytes | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
        upload_timeout_s: float = 60.0,
        mentions: list[str] | None = None,
        view_once: bool = False,
        status_jid_list: list[str] | None = None,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
    ) -> str:
        """
        Upload and send a video message.

        Notes:
        - `seconds` is optional; if omitted we attempt a best-effort MP4 duration probe.
        - `jpeg_thumbnail` is optional (WhatsApp clients often include it, but it's not required).
        """

        from .media import probe_mp4_duration_s
        from .proto import WAProto_pb2 as proto

        media_type = "gif" if gif_playback else "video"
        enc = encrypt_media_bytes(data, media_type=media_type)
        up = await self._upload_encrypted_media(
            media_type=media_type, enc=enc, timeout_s=upload_timeout_s
        )

        if seconds is None:
            dur = probe_mp4_duration_s(data)
            if dur is not None:
                seconds = max(int(dur + 0.5), 0)

        msg = proto.Message()
        vm = msg.videoMessage
        vm.url = up.media_url
        vm.directPath = up.direct_path
        vm.mediaKey = enc.media_key
        vm.fileSha256 = enc.file_sha256
        vm.fileEncSha256 = enc.file_enc_sha256
        vm.fileLength = int(enc.file_length)
        vm.mimetype = mimetype
        vm.mediaKeyTimestamp = int(time.time())
        vm.gifPlayback = bool(gif_playback)
        if view_once:
            vm.viewOnce = True
        if caption:
            vm.caption = caption
        if seconds is not None:
            vm.seconds = int(seconds)
        if width is not None:
            vm.width = int(width)
        if height is not None:
            vm.height = int(height)
        if jpeg_thumbnail is not None:
            vm.jpegThumbnail = bytes(jpeg_thumbnail)

        msg.messageContextInfo.messageSecret = secrets.token_bytes(32)

        return await self._send_proto_message(
            jid,
            msg,
            stanza_type="media",
            enc_extra_attrs={"mediatype": media_type},
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
            mentions=mentions,
            view_once=view_once,
            status_jid_list=status_jid_list,
        )

    async def _send_sticker_payload(
        self,
        jid: str,
        data: bytes,
        *,
        mimetype: str = "image/webp",
        is_animated: bool | None = None,
        width: int | None = None,
        height: int | None = None,
        png_thumbnail: bytes | None = None,
        audio_data: bytes | None = None,
        audio_seconds: int | None = None,
        waveform: bytes | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
        upload_timeout_s: float = 30.0,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
    ) -> str:
        """
        Upload and send a sticker.

        Sticker files are typically WebP. Width/height are optional; we attempt a
        best-effort WebP dimension probe if omitted.
        """

        from .media import probe_webp_size
        from .proto import WAProto_pb2 as proto

        if width is None or height is None:
            size = probe_webp_size(data)
            if size:
                width = width or size[0]
                height = height or size[1]

        enc = encrypt_media_bytes(data, media_type="sticker")
        up = await self._upload_encrypted_media(
            media_type="sticker", enc=enc, timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        sm = msg.stickerMessage
        sm.url = up.media_url
        sm.directPath = up.direct_path
        sm.mediaKey = enc.media_key
        sm.fileSha256 = enc.file_sha256
        sm.fileEncSha256 = enc.file_enc_sha256
        sm.fileLength = int(enc.file_length)
        sm.mimetype = mimetype
        sm.mediaKeyTimestamp = int(time.time())
        if width is not None:
            sm.width = int(width)
        if height is not None:
            sm.height = int(height)
        if is_animated is not None:
            sm.isAnimated = bool(is_animated)
        if png_thumbnail is not None:
            sm.pngThumbnail = bytes(png_thumbnail)
        if audio_data is not None:
            audio_enc = encrypt_media_bytes(audio_data, media_type="audio")
            audio_up = await self._upload_encrypted_media(
                media_type="audio", enc=audio_enc, timeout_s=upload_timeout_s
            )
            audio = sm.audioMessage
            audio.url = audio_up.media_url
            audio.directPath = audio_up.direct_path
            audio.mediaKey = audio_enc.media_key
            audio.fileSha256 = audio_enc.file_sha256
            audio.fileEncSha256 = audio_enc.file_enc_sha256
            audio.fileLength = int(audio_enc.file_length)
            audio.mimetype = "audio/ogg; codecs=opus"
            audio.mediaKeyTimestamp = int(time.time())
            audio.seconds = int(audio_seconds or 0)
            audio.ptt = True
            if waveform is not None:
                audio.waveform = bytes(waveform)

        msg.messageContextInfo.messageSecret = secrets.token_bytes(32)

        return await self._send_proto_message(
            jid,
            msg,
            stanza_type="media",
            enc_extra_attrs={"mediatype": "sticker"},
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
        )

    async def _send_contact_payload(
        self,
        jid: str,
        *,
        display_name: str,
        vcard: str,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
    ) -> str:
        """
        Send a single vCard contact.

        `vcard` should be a VCF/vCard string (e.g. "BEGIN:VCARD...END:VCARD").
        """

        from .proto import WAProto_pb2 as proto

        if not display_name:
            raise ValueError("display_name is required")
        if not vcard:
            raise ValueError("vcard is required")

        msg = proto.Message()
        msg.contactMessage.displayName = display_name
        msg.contactMessage.vcard = vcard
        msg.messageContextInfo.messageSecret = secrets.token_bytes(32)

        return await self._send_proto_message(
            jid,
            msg,
            stanza_type="media",
            enc_extra_attrs={"mediatype": "vcard"},
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
        )

    async def _send_contacts_payload(
        self,
        jid: str,
        contacts: list[tuple[str, str]],
        *,
        display_name: str | None = None,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
        fanout: bool = True,
        include_phash: bool = False,
        wait_ack: bool = False,
        timeout_s: float = 15.0,
    ) -> str:
        """
        Send multiple vCard contacts in a single message.

        `contacts` is a list of `(display_name, vcard_string)` tuples.
        """

        from .proto import WAProto_pb2 as proto

        if not contacts:
            raise ValueError("contacts is empty")

        msg = proto.Message()
        cam = msg.contactsArrayMessage
        if display_name:
            cam.displayName = display_name
        for dn, vcf in contacts:
            c = cam.contacts.add()
            c.displayName = dn
            c.vcard = vcf
        msg.messageContextInfo.messageSecret = secrets.token_bytes(32)

        return await self._send_proto_message(
            jid,
            msg,
            stanza_type="media",
            enc_extra_attrs={"mediatype": "contact_array"},
            quoted=quoted,
            fanout=fanout,
            include_phash=include_phash,
            wait_ack=wait_ack,
            timeout_s=timeout_s,
        )

    async def download_message_media(
        self, msg: WAProtoMessage | WAWebMessageInfo, *, validate: bool = True
    ) -> bytes:
        """
        Download & decrypt media bytes for an (already decrypted) proto message.

        Supports: imageMessage, audioMessage, documentMessage, videoMessage, stickerMessage.

        Accepts a WAProto ``Message`` from ``WAMessage.message`` or a
        ``WebMessageInfo`` wrapper. Returns the decrypted media bytes.
        """

        # Import lazily; big.
        from .proto import WAProto_pb2 as proto

        inner = msg
        if isinstance(msg, proto.WebMessageInfo) and msg.HasField("message"):
            inner = msg.message
        inner = normalize_message_content(inner)

        media_type: str | None = None
        url: str | None = None
        direct_path: str | None = None
        media_key: bytes | None = None
        exp_file_sha256: bytes | None = None

        if hasattr(inner, "HasField") and inner.HasField("imageMessage"):
            m = inner.imageMessage
            media_type = "image"
            url = str(m.url) if m.url else None
            direct_path = str(m.directPath) if m.directPath else None
            media_key = bytes(m.mediaKey) if m.mediaKey else None
            exp_file_sha256 = bytes(m.fileSha256) if m.fileSha256 else None
        elif hasattr(inner, "HasField") and inner.HasField("audioMessage"):
            m = inner.audioMessage
            media_type = "ptt" if bool(m.ptt) else "audio"
            url = str(m.url) if m.url else None
            direct_path = str(m.directPath) if m.directPath else None
            media_key = bytes(m.mediaKey) if m.mediaKey else None
            exp_file_sha256 = bytes(m.fileSha256) if m.fileSha256 else None
        elif hasattr(inner, "HasField") and inner.HasField("documentMessage"):
            m = inner.documentMessage
            media_type = "document"
            url = str(m.url) if m.url else None
            direct_path = str(m.directPath) if m.directPath else None
            media_key = bytes(m.mediaKey) if m.mediaKey else None
            exp_file_sha256 = bytes(m.fileSha256) if m.fileSha256 else None
        elif hasattr(inner, "HasField") and inner.HasField("videoMessage"):
            m = inner.videoMessage
            media_type = "gif" if bool(getattr(m, "gifPlayback", False)) else "video"
            url = str(m.url) if m.url else None
            direct_path = str(m.directPath) if m.directPath else None
            media_key = bytes(m.mediaKey) if m.mediaKey else None
            exp_file_sha256 = bytes(m.fileSha256) if m.fileSha256 else None
        elif hasattr(inner, "HasField") and inner.HasField("stickerMessage"):
            m = inner.stickerMessage
            media_type = "sticker"
            url = str(m.url) if m.url else None
            direct_path = str(m.directPath) if m.directPath else None
            media_key = bytes(m.mediaKey) if m.mediaKey else None
            exp_file_sha256 = bytes(m.fileSha256) if m.fileSha256 else None

        if not media_type or not media_key or (not direct_path and not url):
            raise MediaDownloadError("message has no downloadable media")

        try:
            data = await download_and_decrypt_media(
                direct_path=direct_path,
                url=url,
                media_key=media_key,
                media_type=media_type,
                validate_mac=validate,
            )
        except Exception as e:
            raise MediaDownloadError(str(e)) from e

        if validate and exp_file_sha256:
            import hashlib

            got = hashlib.sha256(data).digest()
            if got != exp_file_sha256:
                raise MediaDownloadError("media plaintext sha256 mismatch")

        return data

    async def update_media_message(
        self, message: WAMessage, *, timeout_s: float = 60.0
    ) -> WAMessage:
        """Ask the linked phone to re-upload expired media, then update its URL."""
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        media = normalize_message_content(message.message)
        media_content = next(
            (
                getattr(media, name)
                for name in (
                    "imageMessage",
                    "videoMessage",
                    "audioMessage",
                    "documentMessage",
                    "stickerMessage",
                )
                if media.HasField(name)
            ),
            None,
        )
        if media_content is None or not media_content.mediaKey:
            raise MediaRetryError("message has no media key", status_code=400)
        if not message.key.id or not message.key.remote_jid:
            raise MediaRetryError("message key is incomplete", status_code=400)
        me = self.socket.auth.creds.me
        if not me or not me.id:
            raise RuntimeError("not authenticated")

        # Mirrors Baileys' encryptMediaRetryRequest / Media Retry Notification HKDF label.
        from .proto import WAProto_pb2 as proto

        msg_id = message.key.id
        retry_key = hkdf_sha256(
            ikm=bytes(media_content.mediaKey),
            length=32,
            salt=b"",
            info=b"WhatsApp Media Retry Notification",
        )
        iv = secrets.token_bytes(12)
        receipt = proto.ServerErrorReceipt(stanzaId=msg_id).SerializeToString()
        ciphertext = aes_encrypt_gcm(receipt, key=retry_key, iv=iv, aad=msg_id.encode())
        rmr_attrs = {"jid": message.key.remote_jid, "from_me": str(message.key.from_me).lower()}
        if message.key.participant:
            rmr_attrs["participant"] = message.key.participant
        request = BinaryNode(
            tag="receipt",
            attrs={"id": msg_id, "to": jid_normalized_user(me.id) or me.id, "type": "server-error"},
            content=[
                BinaryNode(
                    tag="encrypt",
                    attrs={},
                    content=[
                        BinaryNode(tag="enc_p", attrs={}, content=ciphertext),
                        BinaryNode(tag="enc_iv", attrs={}, content=iv),
                    ],
                ),
                BinaryNode(tag="rmr", attrs=rmr_attrs),
            ],
        )

        event_name = "messages.media-update"
        future = self.socket.events.wait_for_future(
            event_name,
            predicate=lambda updates: any(update.get("key", {}).id == msg_id for update in updates),
        )
        try:
            await self.socket.send_node(request)
            updates = await asyncio.wait_for(future, timeout=timeout_s)
        except TimeoutError as error:
            raise MediaRetryError(
                "timed out waiting for media re-upload", status_code=408
            ) from error
        finally:
            self.socket.events._remove_waiter_future(event_name, future)

        result = next(update for update in updates if update.get("key", {}).id == msg_id)
        if result.get("error"):
            raise result["error"]
        media_update = result.get("media")
        if not media_update:
            raise MediaRetryError("media re-upload response has no media payload", status_code=404)
        try:
            notification = proto.MediaRetryNotification.FromString(
                aes_decrypt_gcm(
                    media_update["ciphertext"],
                    key=retry_key,
                    iv=media_update["iv"],
                    aad=msg_id.encode(),
                )
            )
        except Exception as error:
            raise MediaRetryError(
                "could not decrypt media re-upload response", status_code=412
            ) from error

        status_codes = {
            proto.MediaRetryNotification.ResultType.GENERAL_ERROR: 418,
            proto.MediaRetryNotification.ResultType.NOT_FOUND: 404,
            proto.MediaRetryNotification.ResultType.DECRYPTION_ERROR: 412,
        }
        if notification.result != proto.MediaRetryNotification.ResultType.SUCCESS:
            result_name = proto.MediaRetryNotification.ResultType.Name(notification.result)
            raise MediaRetryError(
                f"phone could not re-upload media ({result_name})",
                status_code=status_codes.get(notification.result, 404),
                data=notification,
            )
        if not notification.directPath:
            raise MediaRetryError(
                "media re-upload response has no direct path", status_code=404, data=notification
            )

        media_content.directPath = notification.directPath
        media_content.url = url_from_direct_path(notification.directPath)
        await self.socket.events.emit(
            "messages.update", [{"key": message.key, "update": {"message": message.message}}]
        )
        return message

    async def _send_proto_message(
        self,
        jid: str,
        msg: Any,
        *,
        stanza_type: str,
        enc_extra_attrs: dict[str, str] | None,
        quoted: WAMessage | QuotedMessage | WAMessageKey | None = None,
        fanout: bool,
        include_phash: bool,
        wait_ack: bool,
        timeout_s: float,
        mentions: list[str] | None = None,
        view_once: bool = False,
        status_jid_list: list[str] | None = None,
        additional_nodes: list[BinaryNode] | None = None,
    ) -> str:
        from .proto import WAProto_pb2 as proto

        if quoted is not None and not jid.endswith("@newsletter"):
            quoted_key, quoted_message = _quoted_message_parts(quoted)
            context = _content_context_info(msg)
            if context is None:
                raise ValueError("quoted is not supported for this message type")
            me = self.socket.auth.creds.me if quoted_key.from_me else None
            if quoted_key.from_me and me:
                participant = me.id
            else:
                participant = quoted_key.participant or quoted_key.remote_jid or jid
            context.participant = jid_normalized_user(participant) or participant
            context.stanzaId = quoted_key.id
            if quoted_key.remote_jid:
                target_chat = jid_normalized_user(jid) or jid
                quoted_chat = jid_normalized_user(quoted_key.remote_jid) or quoted_key.remote_jid
                if quoted_chat != target_chat:
                    context.remoteJid = quoted_chat
            if quoted_message is not None:
                context.quotedMessage.CopyFrom(quoted_message)

        if mentions:
            if msg.HasField("conversation"):
                msg.extendedTextMessage.text = msg.conversation
                msg.ClearField("conversation")
            for field_name in (
                "extendedTextMessage",
                "imageMessage",
                "audioMessage",
                "videoMessage",
            ):
                if msg.HasField(field_name):
                    getattr(msg, field_name).contextInfo.mentionedJid.extend(mentions)
                    break
        if view_once:
            wrapper = proto.Message()
            if msg.HasField("messageContextInfo"):
                wrapper.messageContextInfo.CopyFrom(msg.messageContextInfo)
                msg.ClearField("messageContextInfo")
            wrapper.viewOnceMessage.message.CopyFrom(msg)
            if not wrapper.messageContextInfo.messageSecret:
                wrapper.messageContextInfo.messageSecret = secrets.token_bytes(32)
            msg = wrapper

        # Keep alternates fresh if creds were updated after init.
        self._seed_jid_alternates_from_creds()

        dest_primary = jid_normalized_user(jid) or jid
        dest_alt = self._alt_jid_preserve_device(dest_primary)
        dest_candidates = [dest_primary]
        if dest_alt and dest_alt not in dest_candidates:
            dest_candidates.append(dest_alt)

        last_reject: SendRejectedError | None = None
        for dest_jid in dest_candidates:
            try:
                msg_id = await self._send_message_once(
                    dest_jid,
                    msg,
                    stanza_type=stanza_type,
                    enc_extra_attrs=enc_extra_attrs,
                    fanout=fanout,
                    include_phash=include_phash,
                    wait_ack=wait_ack,
                    timeout_s=timeout_s,
                    status_jid_list=status_jid_list,
                    additional_nodes=additional_nodes,
                )
                return msg_id
            except SendRejectedError as e:
                last_reject = e
                # Some servers reject LID-only addressing without a usable mapping; retry with alternate if known.
                if e.code == "479" and dest_alt and dest_jid != dest_alt:
                    continue
                raise

        assert last_reject is not None
        raise last_reject

    async def _send_newsletter_message(
        self, jid: str, msg: Any, *, wait_ack: bool, timeout_s: float
    ) -> str:
        """Send the protobuf plaintext envelope used by WhatsApp newsletters."""
        inner = normalize_message_content(msg)
        if inner.HasField("reactionMessage"):
            stanza_type = "reaction"
        elif any(
            inner.HasField(field)
            for field in ("pollCreationMessage", "pollCreationMessageV2", "pollCreationMessageV3")
        ):
            stanza_type = "poll"
        elif any(
            inner.HasField(field)
            for field in (
                "imageMessage",
                "videoMessage",
                "audioMessage",
                "documentMessage",
                "stickerMessage",
                "contactMessage",
                "contactsArrayMessage",
            )
        ):
            stanza_type = "media"
        else:
            stanza_type = "text"

        msg_id = self.signal.new_message_id()
        tag_event = f"tag:{msg_id}"
        fut = self.socket.events.wait_for_future(tag_event) if wait_ack else None
        await self.socket.send_node(
            BinaryNode(
                tag="message",
                attrs={"id": msg_id, "to": jid, "type": stanza_type},
                content=[BinaryNode(tag="plaintext", attrs={}, content=msg.SerializeToString())],
            )
        )
        if fut is not None:
            try:
                ack = await asyncio.wait_for(fut, timeout=timeout_s)
            finally:
                self.socket.events._remove_waiter_future(tag_event, fut)
            if isinstance(ack, BinaryNode) and ack.attrs.get("class") == "message":
                error = ack.attrs.get("error")
                if error:
                    raise SendRejectedError(code=str(error), ack_attrs=dict(ack.attrs))

        me = self.socket.auth.creds.me
        timestamp_s = int(time.time())
        self.store.upsert_chat(ChatInfo(jid=jid))
        self.store.add_message(
            MessageInfo(
                id=msg_id,
                chat_jid=jid,
                sender_jid=jid_normalized_user(me.id) if me else None,
                timestamp_s=timestamp_s,
                text=extract_message_text(inner),
                from_me=True,
                raw=msg,
            )
        )
        return msg_id

    async def _send_message_once(
        self,
        dest_jid: str,
        msg: Any,
        *,
        stanza_type: str,
        enc_extra_attrs: dict[str, str] | None,
        fanout: bool,
        include_phash: bool,
        wait_ack: bool,
        timeout_s: float,
        status_jid_list: list[str] | None = None,
        additional_nodes: list[BinaryNode] | None = None,
    ) -> str:
        """
        Internal send helper. `dest_jid` must be a normalized user JID.
        """

        from .proto import WAProto_pb2 as proto

        me = self.socket.auth.creds.me
        if not me:
            raise RuntimeError("not authenticated")

        dest_dec = jid_decode(dest_jid)
        if not dest_dec or not dest_dec.user or not dest_dec.server:
            raise ValueError(f"invalid destination jid: {dest_jid!r}")

        dest_server = "s.whatsapp.net" if dest_dec.server == "c.us" else dest_dec.server

        if dest_server == "newsletter":
            return await self._send_newsletter_message(
                dest_jid, msg, wait_ack=wait_ack, timeout_s=timeout_s
            )

        me_pn = jid_decode(me.id)
        if not me_pn or not me_pn.user:
            raise RuntimeError("invalid `me.id` in auth creds")

        me_lid = jid_decode(me.lid) if me.lid else None

        is_status = dest_jid == STATUS_JID
        if dest_server == "g.us" or is_status:
            # Groups and Status use Sender Keys plus per-device key distribution.
            group = None if is_status else await self.socket.group_metadata(dest_jid)

            # Learn LID<->PN mappings advertised in group metadata (best-effort).
            for p in group.participants if group else ():
                if (
                    p.phone_number
                    and p.id.endswith("@lid")
                    and p.phone_number.endswith("@s.whatsapp.net")
                ):
                    self._remember_jid_mapping(p.phone_number, p.id)
                if p.lid and p.id.endswith("@s.whatsapp.net") and p.lid.endswith("@lid"):
                    self._remember_jid_mapping(p.id, p.lid)

            addressing_mode = (group.addressing_mode or "lid") if group else "lid"
            group_sender_identity = me.lid if addressing_mode == "lid" and me.lid else me.id

            stanza_attrs: dict[str, str] = {} if is_status else {"addressing_mode": addressing_mode}
            if group and group.ephemeral_duration and int(group.ephemeral_duration) > 0:
                stanza_attrs["expiration"] = str(int(group.ephemeral_duration))

            participant_ids = (
                [p.id for p in group.participants if p.id] if group else status_jid_list or []
            )
            devices = await self.socket.get_usync_devices(participant_ids, context="message")

            sender_key_map: dict[str, bool] = {}
            if not is_status:
                try:
                    raw = (await self.socket.auth.keys.get("sender-key-memory", [dest_jid])).get(
                        dest_jid
                    )
                    if isinstance(raw, dict):
                        sender_key_map = {str(k): bool(v) for k, v in raw.items()}
                except Exception:
                    sender_key_map = {}

            # Encode WhatsApp proto.Message and apply WA random padding.
            msg_bytes = encode_wa_message_bytes(msg.SerializeToString())

            # Encrypt group message and obtain the current sender-key distribution message.
            ciphertext, dist_bytes = await self.signal.encrypt_group_message(
                group_jid=dest_jid,
                me_jid=group_sender_identity,
                data=msg_bytes,
            )

            # Filter devices that need sender-key distribution.
            sender_key_recipients: list[str] = []
            for dj in devices:
                if not is_status and sender_key_map.get(dj):
                    continue
                d = jid_decode(dj)
                if not d or not d.server:
                    continue
                # Avoid hosted domains and device 99 (matches Baileys safeguards).
                if str(d.server).startswith("hosted"):
                    continue
                if int(d.device or 0) == 99:
                    continue
                sender_key_recipients.append(dj)
                if not is_status:
                    sender_key_map[dj] = True

            include_device_identity = False
            to_nodes: list[BinaryNode] = []

            if sender_key_recipients:
                await self._assert_sessions(sender_key_recipients)

                dmsg = proto.Message()
                dmsg.senderKeyDistributionMessage.groupId = dest_jid
                dmsg.senderKeyDistributionMessage.axolotlSenderKeyDistributionMessage = dist_bytes
                dmsg.messageContextInfo.messageSecret = secrets.token_bytes(32)
                dmsg_bytes = encode_wa_message_bytes(dmsg.SerializeToString())

                for r in sender_key_recipients:
                    enc_type, enc_bytes = await self.signal.encrypt_message(r, data=dmsg_bytes)
                    if enc_type == "pkmsg":
                        include_device_identity = True
                    enc_attrs: dict[str, str] = {"v": "2", "type": enc_type}
                    if enc_extra_attrs:
                        enc_attrs.update(enc_extra_attrs)
                    to_nodes.append(
                        BinaryNode(
                            tag="to",
                            attrs={"jid": r},
                            content=[BinaryNode(tag="enc", attrs=enc_attrs, content=enc_bytes)],
                        )
                    )

            stanza_content: list[BinaryNode] = []
            if to_nodes:
                stanza_content.append(BinaryNode(tag="participants", attrs={}, content=to_nodes))

            enc_attrs2: dict[str, str] = {"v": "2", "type": "skmsg"}
            if enc_extra_attrs:
                enc_attrs2.update(enc_extra_attrs)
            stanza_content.append(BinaryNode(tag="enc", attrs=enc_attrs2, content=ciphertext))
            stanza_content.extend(additional_nodes or [])

            if include_device_identity and isinstance(
                self.socket.auth.creds.account, (bytes, bytearray, memoryview)
            ):
                stanza_content.append(
                    BinaryNode(
                        tag="device-identity",
                        attrs={},
                        content=bytes(self.socket.auth.creds.account),
                    )
                )

            if not is_status:
                with contextlib.suppress(Exception):
                    await self.socket.auth.keys.set(
                        {"sender-key-memory": {dest_jid: sender_key_map}}
                    )

            msg_id = self.signal.new_message_id()
            fut = None
            tag_event = f"tag:{msg_id}"
            if wait_ack:
                fut = self.socket.events.wait_for_future(tag_event)

            attrs = {"id": msg_id, "to": dest_jid, "type": stanza_type, **stanza_attrs}
            await self.socket.send_node(
                BinaryNode(tag="message", attrs=attrs, content=stanza_content)
            )

            if fut is not None:
                try:
                    ack = await asyncio.wait_for(fut, timeout=timeout_s)
                finally:
                    self.socket.events._remove_waiter_future(tag_event, fut)
                if (
                    isinstance(ack, BinaryNode)
                    and ack.tag == "ack"
                    and ack.attrs.get("class") == "message"
                ):
                    err = ack.attrs.get("error")
                    if err:
                        raise SendRejectedError(code=str(err), ack_attrs=dict(ack.attrs))

            # Best-effort local echo for demos.
            now_s = int(time.time())
            text = extract_message_text(msg)
            self.store.upsert_chat(ChatInfo(jid=dest_jid))
            self.store.add_message(
                MessageInfo(
                    id=msg_id,
                    chat_jid=dest_jid,
                    sender_jid=jid_normalized_user(me.id) or me.id,
                    timestamp_s=now_s,
                    text=text,
                    from_me=True,
                    raw=msg,
                )
            )
            return msg_id

        # Addressing consistency: match our sender identity to the conversation context.
        sender_identity = (
            jid_encode(me_lid.user, "lid")
            if dest_server == "lid" and me_lid and me_lid.user
            else jid_encode(me_pn.user, "s.whatsapp.net")
        )

        # Enumerate all recipient devices (our devices + target devices) via USync.
        device_jids = await self.socket.get_usync_devices(
            [sender_identity, dest_jid], context="message"
        )
        if not device_jids:
            # Best-effort fallback: send to device 0 of the destination and our phone JID.
            device_jids = [dest_jid]
            if dest_jid != sender_identity:
                device_jids.append(sender_identity)

        # Split recipients into "own devices" (DSM) vs "other devices" (raw message).
        me_pn_user = me_pn.user
        me_lid_user = me_lid.user if me_lid and me_lid.user else None
        me_recipients: list[str] = []
        other_recipients: list[str] = []
        for r in device_jids:
            r_dec = jid_decode(r)
            if not r_dec or not r_dec.user:
                continue

            # Exclude exact sender device, even if the server reports it under a hosted domain.
            if (
                r_dec.device is not None
                and int(r_dec.device) == int(me_pn.device or 0)
                and (
                    r_dec.user == me_pn_user
                    or (me_lid_user is not None and r_dec.user == me_lid_user)
                )
            ):
                continue

            is_me = r_dec.user == me_pn_user or (
                me_lid_user is not None and r_dec.user == me_lid_user
            )
            if is_me:
                me_recipients.append(r)
            else:
                other_recipients.append(r)

        if not fanout:
            # Debug/compat mode: only send to device 0 recipients.
            def _is_device0(j: str) -> bool:
                d = jid_decode(j)
                return bool(d and d.device is None)

            me_recipients = [r for r in me_recipients if _is_device0(r)]
            other_recipients = [r for r in other_recipients if _is_device0(r)]

        all_recipients = list(dict.fromkeys(me_recipients + other_recipients))
        if not all_recipients:
            raise RuntimeError("no recipients resolved for message send")

        await self._assert_sessions(all_recipients)

        # Encode WhatsApp proto.Message and apply WA random padding.
        msg_bytes = encode_wa_message_bytes(msg.SerializeToString())

        dsm = proto.Message()
        dsm.deviceSentMessage.destinationJid = dest_jid
        dsm.deviceSentMessage.message.CopyFrom(msg)
        # DSM wrapper should carry the same context info (incl. message secret).
        dsm.messageContextInfo.CopyFrom(msg.messageContextInfo)
        dsm_bytes = encode_wa_message_bytes(dsm.SerializeToString())

        participant_nodes: list[BinaryNode] = []
        include_device_identity = False

        phash = (
            generate_participant_hash_v2(all_recipients)
            if (include_phash and all_recipients)
            else None
        )

        # Own devices get DSM, other devices get the raw message.
        for r in all_recipients:
            payload = dsm_bytes if r in me_recipients else msg_bytes
            enc_type, enc_bytes = await self.signal.encrypt_message(r, data=payload)
            if enc_type == "pkmsg":
                include_device_identity = True
            participant_enc_attrs: dict[str, str] = {"v": "2", "type": enc_type}
            if enc_extra_attrs:
                participant_enc_attrs.update(enc_extra_attrs)
            if phash:
                participant_enc_attrs["phash"] = phash
            participant_nodes.append(
                BinaryNode(
                    tag="to",
                    attrs={"jid": r},
                    content=[
                        BinaryNode(tag="enc", attrs=participant_enc_attrs, content=enc_bytes),
                    ],
                )
            )

        message_content: list[BinaryNode] = [
            BinaryNode(tag="participants", attrs={}, content=participant_nodes),
        ]

        if include_device_identity and isinstance(
            self.socket.auth.creds.account, (bytes, bytearray, memoryview)
        ):
            message_content.append(
                BinaryNode(
                    tag="device-identity", attrs={}, content=bytes(self.socket.auth.creds.account)
                )
            )

        async def _lookup_tc_token(j: str) -> bytes | None:
            try:
                res = await self.socket.auth.keys.get("tctoken", [j])
            except Exception:
                return None
            raw = res.get(j)
            if isinstance(raw, (bytes, bytearray, memoryview)):
                return bytes(raw)
            if isinstance(raw, dict):
                tok = raw.get("token")
                if isinstance(tok, (bytes, bytearray, memoryview)):
                    return bytes(tok)
            return None

        # Attach trusted-contact token if available (anti-abuse).
        tc_token = await _lookup_tc_token(dest_jid)
        if tc_token is None:
            alt = self._alt_jid_preserve_device(dest_jid)
            if alt:
                tc_token = await _lookup_tc_token(alt)
        if tc_token is not None:
            message_content.append(BinaryNode(tag="tctoken", attrs={}, content=tc_token))
        message_content.extend(additional_nodes or [])

        msg_id = self.signal.new_message_id()
        fut = None
        tag_event = f"tag:{msg_id}"
        if wait_ack:
            fut = self.socket.events.wait_for_future(tag_event)

        await self.socket.send_node(
            BinaryNode(
                tag="message",
                attrs={"id": msg_id, "to": dest_jid, "type": stanza_type},
                content=message_content,
            )
        )

        if fut is not None:
            try:
                ack = await asyncio.wait_for(fut, timeout=timeout_s)
            finally:
                self.socket.events._remove_waiter_future(tag_event, fut)
            if (
                isinstance(ack, BinaryNode)
                and ack.tag == "ack"
                and ack.attrs.get("class") == "message"
            ):
                err = ack.attrs.get("error")
                if err:
                    raise SendRejectedError(code=str(err), ack_attrs=dict(ack.attrs))

        # Best-effort local echo for demos.
        now_s = int(time.time())
        text = extract_message_text(msg)
        self.store.upsert_chat(ChatInfo(jid=dest_jid))
        self.store.add_message(
            MessageInfo(
                id=msg_id,
                chat_jid=dest_jid,
                sender_jid=jid_normalized_user(me.id) or me.id,
                timestamp_s=now_s,
                text=text,
                raw=msg,
            )
        )
        return msg_id

    def _upload_media_post_bytes(
        self, url: str, data: bytes, *, timeout_s: float, origin: str = DEFAULT_ORIGIN
    ) -> bytes:
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Origin": origin,
                "User-Agent": "pyleys/0.1",
                "Content-Type": "application/octet-stream",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return cast(bytes, resp.read())
        except urllib.error.HTTPError as e:
            body = b""
            with contextlib.suppress(Exception):
                body = e.read()
            raise MediaUploadError(f"upload http error {e.code}: {body[:200]!r}") from e
        except Exception as e:
            raise MediaUploadError(f"upload failed: {e}") from e

    async def _upload_encrypted_media(
        self,
        *,
        media_type: str,
        enc: EncryptedMedia,
        timeout_s: float = 30.0,
    ) -> MediaUpload:
        """
        Upload encrypted media to MMG using `media_conn` auth + host list.
        """

        last_err: Exception | None = None
        info = await self.socket.refresh_media_conn(force=False)

        # Some accounts return an empty host list; fall back to mmg.whatsapp.net.
        hosts = info.hosts or []
        if not hosts:
            from .socket import MediaHost

            hosts = [MediaHost(hostname="mmg.whatsapp.net")]

        for _attempt in range(2):
            for host in hosts:
                if (
                    host.max_content_length_bytes is not None
                    and len(enc.enc_bytes) > host.max_content_length_bytes
                ):
                    continue
                url = build_upload_url(
                    hostname=host.hostname,
                    auth=info.auth,
                    media_type=media_type,
                    file_enc_sha256=enc.file_enc_sha256,
                )
                try:
                    body = await asyncio.to_thread(
                        self._upload_media_post_bytes,
                        url,
                        enc.enc_bytes,
                        timeout_s=timeout_s,
                    )
                    parsed = parse_upload_response(body)
                    url_val = parsed.get("url")
                    dp_val = parsed.get("direct_path")
                    media_url = str(url_val) if isinstance(url_val, str) and url_val else None
                    direct_path = str(dp_val) if isinstance(dp_val, str) and dp_val else None
                    if direct_path and not media_url:
                        media_url = url_from_direct_path(direct_path)
                    if media_url and direct_path:
                        return MediaUpload(media_url=media_url, direct_path=direct_path)
                    raise MediaUploadError(f"upload response missing url/direct_path: {parsed!r}")
                except Exception as e:
                    last_err = e
                    continue

            # Retry with refreshed media_conn once.
            info = await self.socket.refresh_media_conn(force=True)
            hosts = info.hosts or hosts

        raise MediaUploadError(str(last_err) if last_err else "media upload failed")

    async def request_full_history_sync(self) -> str:
        """
        Full-history requests are intentionally disabled.

        WhatsApp's normal companion sync and Baileys use recent-history
        notifications plus anchored, per-chat on-demand requests. A broad phone
        export can pause primary-device message sync, so use
        :meth:`request_chat_history` instead.
        """
        raise RuntimeError(
            "full history sync is disabled to avoid pausing phone message sync; "
            "use request_chat_history() with a locally stored anchor message"
        )

    async def request_chat_history(self, chat_jid: str, *, count: int = 50) -> str:
        """
        Ask the phone for on-demand history for a single conversation.
        """

        # Import lazily; the generated WAProto module is large.
        from .proto import WAProto_pb2 as proto

        me = self.socket.auth.creds.me
        if not me:
            raise RuntimeError("not authenticated")

        request_id = self.signal.new_message_id()

        pdo = proto.Message.PeerDataOperationRequestMessage()
        pdo.peerDataOperationRequestType = (
            proto.Message.PeerDataOperationRequestType.HISTORY_SYNC_ON_DEMAND
        )
        chat_norm = jid_normalized_user(chat_jid) or chat_jid
        pdo.historySyncOnDemandRequest.chatJid = chat_norm
        pdo.historySyncOnDemandRequest.onDemandMsgCount = int(count)
        if me.lid:
            pdo.historySyncOnDemandRequest.accountLid = me.lid

        # Baileys' on-demand contract requires an "anchor" message key.
        # Use the oldest message we currently have in the local store as the anchor.
        oldest = self.store.oldest_message(chat_norm)
        if not oldest or not oldest.id:
            raise RuntimeError(
                "on-demand history requires a locally stored message for this chat; "
                "wait for normal recent sync or an incoming message before requesting older history"
            )
        pdo.historySyncOnDemandRequest.oldestMsgId = oldest.id
        pdo.historySyncOnDemandRequest.oldestMsgTimestampMs = int(oldest.timestamp_s) * 1000

        from_me: bool | None = oldest.from_me
        try:
            if from_me is None:
                k = getattr(oldest.raw, "key", None)
                fm = getattr(k, "fromMe", None) if k is not None else None
                if isinstance(fm, bool):
                    from_me = fm
        except Exception:
            from_me = None

        if from_me is None:
            me_pn = jid_decode(me.id)
            me_lid = jid_decode(me.lid) if me.lid else None
            sender = jid_decode(oldest.sender_jid) if oldest.sender_jid else None
            sender_user = sender.user if sender else None
            if (sender_user and me_pn and sender_user == me_pn.user) or (
                sender_user and me_lid and me_lid.user and sender_user == me_lid.user
            ):
                from_me = True
            else:
                from_me = False

        pdo.historySyncOnDemandRequest.oldestMsgFromMe = bool(from_me)

        msg = proto.Message()
        msg.protocolMessage.type = (
            proto.Message.ProtocolMessage.Type.PEER_DATA_OPERATION_REQUEST_MESSAGE
        )
        msg.protocolMessage.peerDataOperationRequestMessage.CopyFrom(pdo)

        await self._send_peer_message(msg)
        return request_id

    async def resync_app_state(
        self,
        *,
        collections: list[str] | None = None,
        validate_macs: bool = True,
        fallback_on_mac_mismatch: bool = True,
        timeout_s: float = 60.0,
        max_attempts: int = 6,
    ) -> None:
        """
        Sync app-state collections (chat/contact state) from WhatsApp servers.

        This mirrors Baileys' `resyncAppState` and is required to build a useful
        chat/contact model without relying on full phone history sync.
        """

        from .appstate.keys import expand_app_state_keys
        from .appstate.processor import (
            HashState,
            KeyNotFound,
            MismatchingContentMAC,
            MismatchingIndexMAC,
            PatchMACMismatch,
            PatchSnapshotMACMismatch,
            SnapshotMACMismatch,
            b64_index,
            process_patch,
            process_snapshot,
        )
        from .appstate.sync import ALL_WA_PATCH_NAMES, extract_syncd_patches

        # Import lazily; big.
        from .proto import WAProto_pb2 as proto

        me = self.socket.auth.creds.me
        if not me:
            raise RuntimeError("not authenticated")

        cols = list(collections) if collections else list(ALL_WA_PATCH_NAMES)
        if not cols:
            return

        async with self._app_state_lock:
            # Cache expanded keys by base64 key id to avoid repeated hkdf/proto work.
            expanded_cache: dict[str, Any] = {}

            async def _ensure_expanded_keys(key_ids_b64: set[str]) -> None:
                missing = [k for k in key_ids_b64 if k and k not in expanded_cache]
                if not missing:
                    return
                res = await self.socket.auth.keys.get("app-state-sync-key", missing)
                unresolved: list[str] = []
                for kid_b64 in missing:
                    raw = res.get(kid_b64)
                    if not isinstance(raw, (bytes, bytearray, memoryview)):
                        unresolved.append(kid_b64)
                        continue
                    kd = proto.Message.AppStateSyncKeyData()
                    kd.ParseFromString(bytes(raw))
                    expanded_cache[kid_b64] = expand_app_state_keys(bytes(kd.keyData))

                # If keys are missing locally, ask the primary device to share them.
                if unresolved:
                    await self._request_app_state_sync_keys(unresolved)
                    deadline = time.monotonic() + 12.0
                    pending = list(unresolved)
                    while pending and time.monotonic() < deadline:
                        await asyncio.sleep(0.5)
                        got = await self.socket.auth.keys.get("app-state-sync-key", pending)
                        next_pending: list[str] = []
                        for kid_b64 in pending:
                            raw = got.get(kid_b64)
                            if not isinstance(raw, (bytes, bytearray, memoryview)):
                                next_pending.append(kid_b64)
                                continue
                            kd = proto.Message.AppStateSyncKeyData()
                            kd.ParseFromString(bytes(raw))
                            expanded_cache[kid_b64] = expand_app_state_keys(bytes(kd.keyData))
                        pending = next_pending
                    unresolved = pending

                if unresolved:
                    raise KeyNotFound(f"missing app-state sync key {unresolved[0]}")

            def _get_keys_sync(key_id: bytes) -> Any:
                kid_b64 = base64.b64encode(key_id).decode("ascii")
                keys = expanded_cache.get(kid_b64)
                if keys is None:
                    raise KeyNotFound(f"missing app-state sync key {kid_b64}")
                return keys

            collections_to_handle: set[str] = set(cols)
            attempts: dict[str, int] = {}
            collection_validate_macs: dict[str, bool] = {name: bool(validate_macs) for name in cols}

            while collections_to_handle:
                # Load stored lt-hash states for requested collections.
                states: dict[str, HashState] = {}
                nodes: list[BinaryNode] = []
                for name in list(collections_to_handle):
                    try:
                        got = await self.socket.auth.keys.get("app-state-sync-version", [name])
                    except Exception:
                        got = {name: None}
                    state = HashState.from_store(got.get(name))
                    states[name] = state
                    nodes.append(
                        BinaryNode(
                            tag="collection",
                            attrs={
                                "name": name,
                                "version": str(int(state.version)),
                                "return_snapshot": str(not int(state.version)).lower(),
                            },
                            content=None,
                        )
                    )

                iq = BinaryNode(
                    tag="iq",
                    attrs={"to": S_WHATSAPP_NET, "xmlns": "w:sync:app:state", "type": "set"},
                    content=[BinaryNode(tag="sync", attrs={}, content=nodes)],
                )

                result = await self.socket.query(iq, timeout_s=timeout_s)
                collections_raw = extract_syncd_patches(result)

                # Index by name for easier access; server may omit some.
                by_name: dict[str, Any] = {c.name: c for c in collections_raw if c.name}

                for name in list(collections_to_handle):
                    col = by_name.get(name)
                    if col is None:
                        # Nothing returned; avoid spinning forever.
                        collections_to_handle.discard(name)
                        continue

                    state = states.get(name) or HashState()

                    try:
                        strict_mode = collection_validate_macs.get(name, bool(validate_macs))

                        # Decode snapshot (if present) via ExternalBlobReference.
                        snapshot = None
                        if col.snapshot_bytes:
                            try:
                                blob_ref = proto.ExternalBlobReference()
                                blob_ref.ParseFromString(col.snapshot_bytes)
                                if blob_ref.directPath and blob_ref.mediaKey:
                                    data = await download_and_decrypt_media(
                                        direct_path=str(blob_ref.directPath),
                                        media_key=bytes(blob_ref.mediaKey),
                                        media_type="md-app-state",
                                    )
                                    snap = proto.SyncdSnapshot()
                                    try:
                                        snap.ParseFromString(data)
                                    except Exception:
                                        # Defensive: some servers may compress; try zlib.
                                        snap.ParseFromString(inflate_zlib(data))
                                    snapshot = snap
                            except Exception:
                                snapshot = None

                        # Decode patches
                        patches: list[Any] = []
                        for raw in col.patch_bytes:
                            p = proto.SyncdPatch()
                            p.ParseFromString(raw)
                            if (not p.HasField("version")) and (col.version_attr is not None):
                                # Match Baileys: if missing, derive from collection's version attr.
                                p.version.version = int(col.version_attr) + 1
                            patches.append(p)

                        # External mutations referenced by patches are downloaded lazily per patch.
                        async def _download_external_patch(ext: Any) -> list[Any]:
                            if (
                                not ext
                                or not getattr(ext, "directPath", None)
                                or not getattr(ext, "mediaKey", None)
                            ):
                                return []
                            data = await download_and_decrypt_media(
                                direct_path=str(ext.directPath),
                                media_key=bytes(ext.mediaKey),
                                media_type="md-app-state",
                            )
                            sm = proto.SyncdMutations()
                            try:
                                sm.ParseFromString(data)
                            except Exception:
                                sm.ParseFromString(inflate_zlib(data))
                            return list(sm.mutations)

                        # Prefetch all required app-state keys for this batch (snapshot + patches).
                        needed_keys_b64: set[str] = set()
                        if snapshot is not None:
                            if snapshot.HasField("keyId") and isinstance(
                                snapshot.keyId.id, (bytes, bytearray, memoryview)
                            ):
                                needed_keys_b64.add(
                                    base64.b64encode(bytes(snapshot.keyId.id)).decode("ascii")
                                )
                            for rec in list(snapshot.records):
                                if rec.HasField("keyId") and isinstance(
                                    rec.keyId.id, (bytes, bytearray, memoryview)
                                ):
                                    needed_keys_b64.add(
                                        base64.b64encode(bytes(rec.keyId.id)).decode("ascii")
                                    )

                        for p in patches:
                            if p.HasField("keyId") and isinstance(
                                p.keyId.id, (bytes, bytearray, memoryview)
                            ):
                                needed_keys_b64.add(
                                    base64.b64encode(bytes(p.keyId.id)).decode("ascii")
                                )
                            for m in list(p.mutations):
                                rec = m.record if m.HasField("record") else None
                                if (
                                    rec is not None
                                    and rec.HasField("keyId")
                                    and isinstance(rec.keyId.id, (bytes, bytearray, memoryview))
                                ):
                                    needed_keys_b64.add(
                                        base64.b64encode(bytes(rec.keyId.id)).decode("ascii")
                                    )

                        await _ensure_expanded_keys(needed_keys_b64)

                        # Apply snapshot first (resets state).
                        if snapshot is not None:
                            new_state = HashState()
                            snap_res = process_snapshot(
                                snapshot,
                                new_state,
                                _get_keys_sync,
                                validate_macs=strict_mode,
                                collection_name=name,
                            )
                            state = snap_res.state
                            # Populate indexValueMap from snapshot records.
                            for mm in snap_res.mutation_macs:
                                state.indexValueMap[b64_index(mm.index_mac)] = mm.value_mac
                            for mut in snap_res.mutations:
                                await self._apply_app_state_mutation(mut)

                            await self.socket.auth.keys.set(
                                {"app-state-sync-version": {name: state.to_store()}}
                            )

                        # Apply patches in order.
                        for p in patches:
                            if p.HasField("externalMutations"):
                                extra = await _download_external_patch(p.externalMutations)
                                if extra:
                                    p.mutations.extend(extra)

                            state_for_prev = state

                            def _prev(
                                index_mac: bytes, _state_for_prev: HashState = state_for_prev
                            ) -> bytes | None:
                                return _state_for_prev.indexValueMap.get(b64_index(index_mac))

                            patch_res = process_patch(
                                p,
                                state,
                                _get_keys_sync,
                                _prev,
                                validate_macs=strict_mode,
                                collection_name=name,
                            )
                            state = patch_res.state

                            for mm in patch_res.added_macs:
                                state.indexValueMap[b64_index(mm.index_mac)] = mm.value_mac
                            for im in patch_res.removed_index_macs:
                                state.indexValueMap.pop(b64_index(im), None)

                            for mut in patch_res.mutations:
                                await self._apply_app_state_mutation(mut)

                            await self.socket.auth.keys.set(
                                {"app-state-sync-version": {name: state.to_store()}}
                            )

                        # Decide if we need to fetch more patches.
                        if not col.has_more_patches:
                            collections_to_handle.discard(name)

                    except Exception as e:
                        err_str = str(e).lower()
                        is_mac_mismatch = isinstance(
                            e,
                            (
                                SnapshotMACMismatch,
                                PatchSnapshotMACMismatch,
                                PatchMACMismatch,
                                MismatchingContentMAC,
                                MismatchingIndexMAC,
                            ),
                        ) or ("mac mismatch" in err_str)

                        if (
                            fallback_on_mac_mismatch
                            and collection_validate_macs.get(name, bool(validate_macs))
                            and is_mac_mismatch
                        ):
                            collection_validate_macs[name] = False
                            await self.socket.auth.keys.set(
                                {"app-state-sync-version": {name: None}}
                            )
                            await self.socket.events.emit(
                                "app_state.sync_warning",
                                {
                                    "collection": name,
                                    "error": str(e),
                                    "warning": "MAC validation disabled for this collection; retrying non-strict",
                                },
                            )
                            continue

                        attempts[name] = (attempts.get(name) or 0) + 1
                        # Clear state and retry from scratch a few times, then give up.
                        await self.socket.auth.keys.set({"app-state-sync-version": {name: None}})
                        await self.socket.events.emit(
                            "app_state.sync_error",
                            {"collection": name, "attempt": attempts[name], "error": str(e)},
                        )
                        if attempts[name] >= max_attempts:
                            collections_to_handle.discard(name)

            await self.socket.events.emit("app_state.sync", {"collections": cols})

    async def _request_app_state_sync_keys(self, key_ids_b64: list[str]) -> None:
        """
        Ask the primary device to share specific app-state sync keys.

        This sends a peer protocol message of type `APP_STATE_SYNC_KEY_REQUEST`.
        """

        # Import lazily; big.
        from .proto import WAProto_pb2 as proto

        req = proto.Message.AppStateSyncKeyRequest()
        added = 0
        for kid_b64 in key_ids_b64:
            try:
                raw = base64.b64decode(kid_b64.encode("ascii"), validate=True)
            except Exception:
                continue
            if not raw:
                continue
            req.keyIds.add().keyId = raw
            added += 1

        if added == 0:
            return

        msg = proto.Message()
        msg.protocolMessage.type = proto.Message.ProtocolMessage.Type.APP_STATE_SYNC_KEY_REQUEST
        msg.protocolMessage.appStateSyncKeyRequest.CopyFrom(req)
        await self._send_peer_message(msg)

    async def _apply_app_state_mutation(self, mutation: Any) -> None:
        """
        Apply a decoded app-state mutation to the in-memory demo store (best-effort).

        This focuses on:
        - chat list population (index[1] is the chat id in most mutations)
        - contact names (contactAction / lidContactAction)
        - LID<->PN mapping (pnForLidChatAction)
        """

        try:
            idx = list(getattr(mutation, "index", []) or [])
        except Exception:
            idx = []

        chat_id: str | None = None
        if len(idx) >= 2:
            cand = str(idx[1] or "")
            if cand and "@" in cand:
                chat_id = cand

        if chat_id:
            # Ensure it appears in the chat list.
            self.store.upsert_chat(ChatInfo(jid=chat_id))

        action = getattr(mutation, "action_value", None)
        if action is None:
            return

        # ContactAction (pn/lid ids + user-entered names)
        try:
            if action.HasField("contactAction"):
                ca = action.contactAction
                pn = str(ca.pnJid) if getattr(ca, "pnJid", None) else None
                lid = str(ca.lidJid) if getattr(ca, "lidJid", None) else None
                if pn and lid:
                    self._remember_jid_mapping(pn, lid)
                name = str(ca.fullName or ca.firstName or "") or None
                for j in (pn, lid):
                    if j and self._is_user_like_jid(j):
                        existed = self.store.get_contact(j) is not None
                        self._upsert_contact_info(j, name=name, pn_jid=pn, lid_jid=lid)
                        contact = self.get_contact(j)
                        if contact:
                            await self.socket.events.emit(
                                "contacts.update" if existed else "contacts.upsert", [contact]
                            )
                        # For 1:1 chats, also use the contact name as chat name.
                        existing = self.store.get_chat(j)
                        if (existing is None or not existing.name) and name:
                            self.store.upsert_chat(
                                ChatInfo(jid=j, name=name, pn_jid=pn, lid_jid=lid)
                            )
        except Exception:
            pass

        # LidContactAction (names for LID-only contacts)
        try:
            if action.HasField("lidContactAction") and chat_id and self._is_user_like_jid(chat_id):
                lca = action.lidContactAction
                name = str(lca.fullName or lca.firstName or "") or None
                if name:
                    existed = self.store.get_contact(chat_id) is not None
                    self._upsert_contact_info(chat_id, name=name)
                    contact = self.get_contact(chat_id)
                    if contact:
                        await self.socket.events.emit(
                            "contacts.update" if existed else "contacts.upsert", [contact]
                        )
                    existing = self.store.get_chat(chat_id)
                    if existing is None or not existing.name:
                        self.store.upsert_chat(ChatInfo(jid=chat_id, name=name))
        except Exception:
            pass

        # pnForLidChatAction carries LID->PN mapping.
        try:
            if action.HasField("pnForLidChatAction") and chat_id:
                pn = str(action.pnForLidChatAction.pnJid or "") or None
                if pn:
                    self._remember_jid_mapping(pn, chat_id)
                    self.store.upsert_chat(ChatInfo(jid=chat_id, pn_jid=pn))
                    await self.socket.events.emit("lid-mapping.update", {"lid": chat_id, "pn": pn})
        except Exception:
            pass

        try:
            if action.HasField("archiveChatAction"):
                await self.socket.events.emit(
                    "chats.update",
                    [{"id": chat_id, "archived": bool(action.archiveChatAction.archived)}],
                )
            elif action.HasField("pinAction"):
                await self.socket.events.emit(
                    "chats.update", [{"id": chat_id, "pinned": bool(action.pinAction.pinned)}]
                )
            elif action.HasField("muteAction"):
                await self.socket.events.emit(
                    "chats.update",
                    [
                        {
                            "id": chat_id,
                            "mute_end_timestamp": int(action.muteAction.muteEndTimestamp or 0),
                        }
                    ],
                )
            elif action.HasField("markChatAsReadAction") and action.markChatAsReadAction.read:
                await self.socket.events.emit("chats.update", [{"id": chat_id, "unread_count": 0}])
            elif action.HasField("deleteChatAction") and chat_id:
                await self.socket.events.emit("chats.delete", [chat_id])
            elif action.HasField("lockChatAction"):
                await self.socket.events.emit(
                    "chats.lock", {"id": chat_id, "locked": bool(action.lockChatAction.locked)}
                )
            elif action.HasField("unarchiveChatsSetting"):
                await self.socket.events.emit(
                    "settings.update",
                    {
                        "setting": "unarchiveChats",
                        "value": bool(action.unarchiveChatsSetting.unarchiveChats),
                    },
                )
            elif action.HasField("labelEditAction"):
                await self.socket.events.emit(
                    "labels.edit", {"id": chat_id, "label": action.labelEditAction}
                )
            elif action.HasField("labelAssociationAction"):
                await self.socket.events.emit(
                    "labels.association",
                    {
                        "association": {
                            "label_id": idx[1] if len(idx) > 1 else None,
                            "chat_id": idx[2] if len(idx) > 2 else None,
                        },
                        "type": "add" if action.labelAssociationAction.labeled else "remove",
                    },
                )
            elif action.HasField("deleteMessageForMeAction") and len(idx) >= 4:
                await self.socket.events.emit(
                    "messages.delete",
                    {
                        "keys": [
                            WAMessageKey(
                                remote_jid=str(idx[1]), id=str(idx[2]), from_me=str(idx[3]) == "1"
                            )
                        ]
                    },
                )
            elif action.HasField("starAction") and len(idx) >= 4:
                await self.socket.events.emit(
                    "messages.update",
                    [
                        {
                            "key": WAMessageKey(
                                remote_jid=str(idx[1]), id=str(idx[3]), from_me=str(idx[2]) == "1"
                            ),
                            "update": {"starred": bool(action.starAction.starred)},
                        }
                    ],
                )
            elif action.HasField("localeSetting"):
                await self.socket.events.emit(
                    "settings.update", {"setting": "locale", "value": action.localeSetting}
                )
            elif action.HasField("timeFormatAction"):
                await self.socket.events.emit(
                    "settings.update", {"setting": "timeFormat", "value": action.timeFormatAction}
                )
            elif action.HasField("privacySettingDisableLinkPreviewsAction"):
                await self.socket.events.emit(
                    "settings.update",
                    {
                        "setting": "disableLinkPreviews",
                        "value": action.privacySettingDisableLinkPreviewsAction,
                    },
                )
            elif action.HasField("statusPrivacy"):
                await self.socket.events.emit(
                    "settings.update", {"setting": "statusPrivacy", "value": action.statusPrivacy}
                )
            elif action.HasField("privacySettingRelayAllCalls"):
                await self.socket.events.emit(
                    "settings.update",
                    {
                        "setting": "privacySettingRelayAllCalls",
                        "value": action.privacySettingRelayAllCalls,
                    },
                )
            elif action.HasField("notificationActivitySettingAction"):
                await self.socket.events.emit(
                    "settings.update",
                    {
                        "setting": "notificationActivitySetting",
                        "value": action.notificationActivitySettingAction,
                    },
                )
            elif action.HasField("privacySettingChannelsPersonalisedRecommendationAction"):
                await self.socket.events.emit(
                    "settings.update",
                    {
                        "setting": "channelsPersonalisedRecommendation",
                        "value": action.privacySettingChannelsPersonalisedRecommendationAction,
                    },
                )
        except Exception:
            pass

    async def set_presence(self, available: bool = True) -> None:
        """Set account presence to available or unavailable."""
        await self.socket.send_node(
            BinaryNode(tag="presence", attrs={"type": "available" if available else "unavailable"})
        )

    async def send_chatstate(self, jid: str, state: ChatState) -> None:
        """
        Send a typing/recording indicator (chat state) to a 1:1 chat.

        Mirrors Baileys' `sendPresenceUpdate('composing'|'paused'|'recording', jid)`.
        """

        me = self.socket.auth.creds.me
        if not me:
            raise RuntimeError("not authenticated")

        to_jid = jid_normalized_user(jid) or jid
        dec = jid_decode(to_jid)
        if not dec or not dec.server:
            raise ValueError(f"invalid jid: {jid!r}")

        server = "s.whatsapp.net" if dec.server == "c.us" else dec.server
        is_lid = server == "lid"

        from_jid = me.lid if is_lid and me.lid else me.id
        if not from_jid:
            raise RuntimeError("missing sender jid in creds")

        child_tag = "composing" if state == "recording" else state
        child_attrs = {"media": "audio"} if state == "recording" else {}

        await self.socket.send_node(
            BinaryNode(
                tag="chatstate",
                attrs={"from": from_jid, "to": to_jid},
                content=[BinaryNode(tag=child_tag, attrs=child_attrs, content=None)],
            )
        )

    async def set_typing(self, jid: str, typing: bool = True) -> None:
        """
        Convenience wrapper for typing indications.
        """

        await self.send_chatstate(jid, "composing" if typing else "paused")

    async def set_recording(self, jid: str, recording: bool = True) -> None:
        """
        Convenience wrapper for voice-note recording indications.
        """

        await self.send_chatstate(jid, "recording" if recording else "paused")

    async def _send_peer_message(self, msg: Any) -> None:
        """
        Send an encrypted peer message to the phone (category=peer).
        """

        me = self.socket.auth.creds.me
        if not me:
            raise RuntimeError("not authenticated")

        phone_jid = jid_normalized_user(me.id)

        await self._assert_sessions([phone_jid])

        msg_bytes = encode_wa_message_bytes(msg.SerializeToString())
        enc_type, enc_bytes = await self.signal.encrypt_message(phone_jid, data=msg_bytes)

        stanza_content: list[BinaryNode] = [
            BinaryNode(tag="meta", attrs={"appdata": "default"}),
            BinaryNode(tag="enc", attrs={"v": "2", "type": enc_type}, content=enc_bytes),
        ]
        if enc_type == "pkmsg" and isinstance(
            self.socket.auth.creds.account, (bytes, bytearray, memoryview)
        ):
            stanza_content.append(
                BinaryNode(
                    tag="device-identity", attrs={}, content=bytes(self.socket.auth.creds.account)
                )
            )

        msg_id = self.signal.new_message_id()
        await self.socket.send_node(
            BinaryNode(
                tag="message",
                attrs={
                    "id": msg_id,
                    "to": phone_jid,
                    "type": "text",
                    "category": "peer",
                    "push_priority": "high_force",
                },
                content=stanza_content,
            )
        )

    async def _assert_sessions(self, jids: list[str]) -> None:
        """
        Ensure Signal sessions exist for the given wire JIDs by querying `encrypt` bundles.
        """

        to_fetch: list[str] = []
        for jid in jids:
            with contextlib.suppress(Exception):
                if await self.signal.validate_session(jid):
                    continue
            to_fetch.append(jid)

        if not to_fetch:
            return

        res = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": S_WHATSAPP_NET, "xmlns": "encrypt", "type": "get"},
                content=[
                    BinaryNode(
                        tag="key",
                        attrs={},
                        content=[
                            BinaryNode(tag="user", attrs={"jid": j}, content=None) for j in to_fetch
                        ],
                    )
                ],
            )
        )

        bundles = self._parse_encrypt_iq(res)
        for jid, bundle in bundles.items():
            with contextlib.suppress(Exception):
                await self.signal.inject_outgoing_session(jid, bundle)

    def _parse_encrypt_iq(self, stanza: BinaryNode) -> dict[str, PreKeyBundle]:
        from .signal.repository import PreKeyBundle, PreKeyBundleKey

        def child(n: BinaryNode | None, tag: str) -> BinaryNode | None:
            if not n or not isinstance(n.content, list):
                return None
            for c in n.content:
                if isinstance(c, BinaryNode) and c.tag == tag:
                    return c
            return None

        def children(n: BinaryNode | None, tag: str) -> list[BinaryNode]:
            if not n or not isinstance(n.content, list):
                return []
            out: list[BinaryNode] = []
            for c in n.content:
                if isinstance(c, BinaryNode) and c.tag == tag:
                    out.append(c)
            return out

        def read_int_be(b: bytes) -> int:
            return int.from_bytes(b, "big", signed=False)

        def read_child_bytes(n: BinaryNode, tag: str) -> bytes | None:
            c = child(n, tag)
            if not c:
                return None
            if isinstance(c.content, (bytes, bytearray, memoryview)):
                return bytes(c.content)
            return None

        def parse_key_node(n: BinaryNode, *, with_sig: bool) -> PreKeyBundleKey | None:
            key_id_raw = read_child_bytes(n, "id")
            val_raw = read_child_bytes(n, "value")
            if not key_id_raw or not val_raw:
                return None
            key_id = read_int_be(key_id_raw)
            pub = bytes([5]) + val_raw  # Signal key type prefix
            sig = read_child_bytes(n, "signature") if with_sig else None
            return PreKeyBundleKey(key_id=key_id, public_key=pub, signature=sig)

        out: dict[str, PreKeyBundle] = {}
        list_node = child(stanza, "list")
        for user_node in children(list_node, "user"):
            jid = user_node.attrs.get("jid")
            if not jid:
                continue
            registration_raw = read_child_bytes(user_node, "registration")
            identity_raw = read_child_bytes(user_node, "identity")
            skey_node = child(user_node, "skey")
            key_node = child(user_node, "key")
            if not registration_raw or not identity_raw or not skey_node:
                continue

            reg = read_int_be(registration_raw)
            identity_key = bytes([5]) + identity_raw
            signed_pre = parse_key_node(skey_node, with_sig=True)
            pre = parse_key_node(key_node, with_sig=False) if key_node else None
            if not signed_pre:
                continue

            out[jid] = PreKeyBundle(
                registration_id=reg,
                identity_key=identity_key,
                signed_pre_key=signed_pre,
                pre_key=pre,
            )
        return out

    async def _on_message_stanza(self, stanza: BinaryNode) -> None:
        """
        Best-effort E2E decrypt + history sync ingestion.
        """

        if not isinstance(stanza.content, list):
            return

        # Keep alternates fresh; LID mapping can change after initial sync.
        self._seed_jid_alternates_from_creds()

        from_jid = stanza.attrs.get("from")
        if not from_jid:
            return

        from_decoded = jid_decode(from_jid)
        if from_decoded and from_decoded.server == "newsletter":
            await self._handle_newsletter_stanza(stanza)
            return

        author_jid = stanza.attrs.get("participant") or from_jid

        for child in stanza.content:
            if not isinstance(child, BinaryNode) or child.tag != "enc":
                continue
            enc_type = child.attrs.get("type")
            if enc_type not in ("pkmsg", "msg", "skmsg"):
                continue
            if not isinstance(child.content, (bytes, bytearray, memoryview)):
                continue

            async def _decrypt_one(payload: bytes, *, typ: str) -> None:
                candidates = [author_jid]
                alt = self._alt_jid_preserve_device(author_jid)
                if alt and alt not in candidates:
                    candidates.append(alt)

                try:
                    pt: bytes | None = None
                    last_err: Exception | None = None
                    used: str | None = None
                    for cand in candidates:
                        try:
                            if typ == "skmsg":
                                pt = await self.signal.decrypt_group_message(
                                    group_jid=from_jid,
                                    author_jid=cand,
                                    ciphertext=payload,
                                )
                            else:
                                pt = await self.signal.decrypt_message(
                                    cand, message_type=typ, ciphertext=payload
                                )
                            used = cand
                            break
                        except Exception as e:
                            last_err = e
                            continue

                    if pt is None:
                        assert last_err is not None
                        raise last_err
                except Exception as e:
                    head = payload[:16].hex() if payload else ""
                    await self.socket.events.emit(
                        "message.decrypt_error",
                        {
                            "jid": author_jid,
                            "stanza_id": stanza.attrs.get("id"),
                            "type": typ,
                            "ciphertext_len": len(payload),
                            "ciphertext_head_hex": head,
                            "tried_jids": candidates,
                            "error": str(e),
                        },
                    )
                    return

                try:
                    wa = decode_wa_message_bytes(pt)
                except Exception as e:
                    await self.socket.events.emit(
                        "message.decode_error", {"jid": author_jid, "error": str(e)}
                    )
                    return

                # Import lazily; big.
                from .proto import WAProto_pb2 as proto

                msg = proto.Message()
                try:
                    msg.ParseFromString(wa)
                except Exception as e:
                    await self.socket.events.emit(
                        "message.proto_error", {"jid": author_jid, "error": str(e)}
                    )
                    return

                chat_jid = from_jid
                sender_jid: str | None = author_jid
                inner = msg

                # DeviceSentMessage is used for peer sync (phone <-> companions).
                if msg.HasField("deviceSentMessage") and msg.deviceSentMessage.destinationJid:
                    chat_jid = msg.deviceSentMessage.destinationJid
                    sender_jid = (
                        jid_normalized_user(self.socket.auth.creds.me.id)
                        if self.socket.auth.creds.me
                        else None
                    )
                    if msg.deviceSentMessage.HasField("message"):
                        inner = msg.deviceSentMessage.message

                # Group messages have participant as sender.
                if stanza.attrs.get("participant"):
                    chat_jid = from_jid
                    sender_jid = stanza.attrs.get("participant")

                notify = stanza.attrs.get("notify")
                if notify and sender_jid and self._is_user_like_jid(sender_jid):
                    self._upsert_contact_info(sender_jid, notify=notify)
                if notify and chat_jid and self._is_user_like_jid(chat_jid):
                    # Only populate chat names from `notify` if we don't have a better one yet.
                    existing = self.store.get_chat(chat_jid)
                    if existing is None or not existing.name:
                        self.store.upsert_chat(ChatInfo(jid=chat_jid, name=notify))
                    self._upsert_contact_info(chat_jid, notify=notify)

                text = extract_message_text(inner)
                ts = int(stanza.attrs.get("t") or 0)
                mid = stanza.attrs.get("id") or ""

                if chat_jid:
                    me = self.socket.auth.creds.me
                    my_jid = jid_normalized_user(me.id) if me else None
                    self.store.upsert_chat(ChatInfo(jid=chat_jid))
                    self.store.add_message(
                        MessageInfo(
                            id=mid,
                            chat_jid=chat_jid,
                            sender_jid=sender_jid,
                            timestamp_s=ts,
                            text=text,
                            from_me=sender_jid == my_jid if my_jid else None,
                            raw=inner,
                        )
                    )

                me = self.socket.auth.creds.me
                own_jids: set[str] = set()
                if me:
                    for jid in (me.id, me.lid):
                        normalized = jid_normalized_user(jid) if jid else None
                        if normalized:
                            own_jids.add(normalized)
                quoted_message = extract_quoted_message(inner, chat_jid=chat_jid, own_jids=own_jids)
                decoded_event = {
                    "id": mid,
                    "chat_jid": chat_jid,
                    "sender_jid": sender_jid,
                    "timestamp_s": ts,
                    "text": text,
                    "message": inner,
                    "quoted_message": quoted_message,
                }
                sender = jid_normalized_user(sender_jid) if sender_jid else None
                is_group = chat_jid.endswith("@g.us")
                is_status = chat_jid == STATUS_JID
                message = WAMessage(
                    key=WAMessageKey(
                        remote_jid=chat_jid,
                        id=mid,
                        from_me=bool(sender and sender in own_jids),
                        participant=sender_jid if is_group or is_status else None,
                    ),
                    message_timestamp=ts,
                    message=inner,
                    push_name=notify,
                    quoted_message=quoted_message,
                )
                protocol = inner.protocolMessage if inner.HasField("protocolMessage") else None
                if (
                    protocol is not None
                    and protocol.HasField("memberLabel")
                    and chat_jid.endswith("@g.us")
                ):
                    await self.socket.events.emit(
                        "group.member-tag.update",
                        {
                            "group_id": chat_jid,
                            "participant": sender_jid,
                            "label": protocol.memberLabel.label,
                            "message_timestamp": int(protocol.memberLabel.labelTimestamp or ts),
                        },
                    )
                if (
                    protocol is not None
                    and protocol.type == proto.Message.ProtocolMessage.Type.REVOKE
                ):
                    target = protocol.key
                    if target.id:
                        await self.socket.events.emit(
                            "messages.delete",
                            {
                                "keys": [
                                    WAMessageKey(
                                        remote_jid=target.remoteJid or chat_jid,
                                        id=target.id,
                                        from_me=bool(target.fromMe),
                                        participant=target.participant or None,
                                    )
                                ]
                            },
                        )
                elif (
                    protocol is not None
                    and protocol.type == proto.Message.ProtocolMessage.Type.MESSAGE_EDIT
                ):
                    target = protocol.key
                    if target.id:
                        await self.socket.events.emit(
                            "messages.update",
                            [
                                {
                                    "key": WAMessageKey(
                                        remote_jid=target.remoteJid or chat_jid,
                                        id=target.id,
                                        from_me=bool(target.fromMe),
                                        participant=target.participant or None,
                                    ),
                                    "update": {"message": protocol.editedMessage},
                                }
                            ],
                        )
                if inner.HasField("reactionMessage"):
                    reaction = inner.reactionMessage
                    target = reaction.key
                    await self.socket.events.emit(
                        "messages.reaction",
                        [
                            {
                                "key": WAMessageKey(
                                    remote_jid=target.remoteJid or chat_jid,
                                    id=target.id,
                                    from_me=bool(target.fromMe),
                                    participant=target.participant or None,
                                ),
                                "reaction": {
                                    "text": reaction.text or None,
                                    "sender_jid": sender_jid,
                                },
                            }
                        ],
                    )
                await self.socket.events.emit(
                    "messages.upsert",
                    MessageUpsert(
                        messages=[message],
                        type="append" if stanza.attrs.get("offline") else "notify",
                    ),
                )
                await self.socket.events.emit("message.decrypted", decoded_event)

                # Sender-key distribution messages (enables decrypting group skmsg).
                # Some payloads appear at top-level `Message` even when `deviceSentMessage` is present.
                dist_items: list[Any] = []
                for m in (msg, inner):
                    if hasattr(m, "HasField") and m.HasField("senderKeyDistributionMessage"):
                        dist_items.append(m.senderKeyDistributionMessage)
                    if hasattr(m, "HasField") and m.HasField(
                        "fastRatchetKeySenderKeyDistributionMessage"
                    ):
                        dist_items.append(m.fastRatchetKeySenderKeyDistributionMessage)

                if dist_items:
                    author_candidates = [author_jid]
                    if used and used not in author_candidates:
                        author_candidates.append(used)
                    alt2 = self._alt_jid_preserve_device(author_jid)
                    if alt2 and alt2 not in author_candidates:
                        author_candidates.append(alt2)

                    for it in dist_items:
                        try:
                            group_id = str(it.groupId) if getattr(it, "groupId", None) else ""
                            dist_raw = (
                                bytes(it.axolotlSenderKeyDistributionMessage)
                                if getattr(it, "axolotlSenderKeyDistributionMessage", None)
                                else b""
                            )
                            if not group_id or not dist_raw:
                                continue
                        except Exception:
                            continue

                        for aj in list(dict.fromkeys([j for j in author_candidates if j])):
                            try:
                                await self.signal.process_sender_key_distribution_message(
                                    group_id,
                                    author_jid=aj,
                                    distribution_bytes=dist_raw,
                                )
                            except Exception as e:
                                await self.socket.events.emit(
                                    "sender_key.distribution_error",
                                    {"group": group_id, "author": aj, "error": str(e)},
                                )

                # History sync notifications are protocol messages. Some payloads appear at the
                # top-level `Message` even when `deviceSentMessage` is present, so check both.
                notif = None
                if msg.HasField("protocolMessage") and msg.protocolMessage.HasField(
                    "historySyncNotification"
                ):
                    notif = msg.protocolMessage.historySyncNotification
                elif inner.HasField("protocolMessage") and inner.protocolMessage.HasField(
                    "historySyncNotification"
                ):
                    notif = inner.protocolMessage.historySyncNotification
                if notif is not None:
                    ensure_task(self._handle_history_sync(notif), name="pyleys.history_sync")

                # App state sync key share (store keys for future app-state sync).
                prot = None
                if msg.HasField("protocolMessage"):
                    prot = msg.protocolMessage
                elif inner.HasField("protocolMessage"):
                    prot = inner.protocolMessage
                if prot is not None and int(prot.type or 0) == int(
                    proto.Message.ProtocolMessage.Type.APP_STATE_SYNC_KEY_SHARE
                ):
                    try:
                        await self._handle_app_state_sync_key_share(prot.appStateSyncKeyShare)
                    except Exception as e:
                        await self.socket.events.emit(
                            "app_state.key_share_error", {"error": str(e)}
                        )

            ensure_task(_decrypt_one(bytes(child.content), typ=enc_type), name="pyleys.decrypt.enc")

    async def _handle_newsletter_stanza(self, stanza: BinaryNode) -> None:
        """Decode plaintext newsletter posts and forward channel update events."""
        from_jid = stanza.attrs.get("from")
        if not from_jid:
            return
        author = stanza.attrs.get("participant")
        from .proto import WAProto_pb2 as proto

        for child in _node_children(stanza, "reaction"):
            reaction_node = _node_child(child, "reaction")
            await self.socket.events.emit(
                "newsletter.reaction",
                {
                    "id": from_jid,
                    "server_id": child.attrs.get("message_id"),
                    "reaction": {
                        "code": self._node_text(reaction_node) if reaction_node else None,
                        "count": 1,
                    },
                },
            )

        for child in _node_children(stanza, "view"):
            try:
                count = int(self._node_text(child) or "0")
            except ValueError:
                count = 0
            await self.socket.events.emit(
                "newsletter.view",
                {"id": from_jid, "server_id": child.attrs.get("message_id"), "count": count},
            )

        for child in _node_children(stanza, "participant"):
            await self.socket.events.emit(
                "newsletter-participants.update",
                {
                    "id": from_jid,
                    "author": author,
                    "user": child.attrs.get("jid"),
                    "action": child.attrs.get("action"),
                    "new_role": child.attrs.get("role"),
                },
            )

        for child in _node_children(stanza, "update"):
            settings = _node_child(child, "settings")
            if settings:
                update = {
                    field: self._node_text(node)
                    for field in ("name", "description")
                    if (node := _node_child(settings, field)) is not None
                    and self._node_text(node) is not None
                }
                await self.socket.events.emit(
                    "newsletter-settings.update", {"id": from_jid, "update": update}
                )

        for child in _node_children(stanza, "message"):
            plaintext = _node_child(child, "plaintext")
            if not plaintext or not isinstance(
                plaintext.content, (str, bytes, bytearray, memoryview)
            ):
                continue
            try:
                raw = (
                    plaintext.content.encode("latin-1")
                    if isinstance(plaintext.content, str)
                    else bytes(plaintext.content)
                )
                message = proto.Message()
                message.ParseFromString(raw)
                message_id = child.attrs.get("message_id") or child.attrs.get("server_id")
                timestamp_s = int(child.attrs.get("t", "0"))
                if not message_id or timestamp_s <= 0:
                    continue
            except Exception as error:
                await self.socket.events.emit(
                    "newsletter.message_error", {"id": from_jid, "error": str(error)}
                )
                continue

            quoted_message = extract_quoted_message(message, chat_jid=from_jid)
            item = WAMessage(
                key=WAMessageKey(remote_jid=from_jid, id=message_id, from_me=False),
                message_timestamp=timestamp_s,
                message=message,
                quoted_message=quoted_message,
            )
            self.store.upsert_chat(ChatInfo(jid=from_jid))
            self.store.add_message(
                MessageInfo(
                    id=message_id,
                    chat_jid=from_jid,
                    sender_jid=author,
                    timestamp_s=timestamp_s,
                    text=extract_message_text(message),
                    from_me=False,
                    raw=message,
                )
            )
            await self.socket.events.emit(
                "messages.upsert",
                MessageUpsert(
                    messages=[item], type="append" if stanza.attrs.get("offline") else "notify"
                ),
            )
            await self.socket.events.emit(
                "message.decrypted",
                {
                    "id": message_id,
                    "chat_jid": from_jid,
                    "sender_jid": author,
                    "timestamp_s": timestamp_s,
                    "text": extract_message_text(message),
                    "message": message,
                    "quoted_message": quoted_message,
                },
            )

    async def _handle_app_state_sync_key_share(self, share: Any) -> None:
        """
        Persist app-state sync keys shared by the phone.

        WhatsApp uses these keys to decrypt app-state snapshots/patches (chat/contact state).
        We store them in the auth keystore under `app-state-sync-key` keyed by base64 key id.
        """

        if share is None:
            return
        keys = getattr(share, "keys", None)
        if not keys:
            return

        updates: dict[str, bytes] = {}
        latest: str | None = None

        for item in list(keys):
            try:
                key_id = bytes(item.keyId.keyId) if item.HasField("keyId") else b""
                key_data = item.keyData if item.HasField("keyData") else None
                if not key_id or key_data is None:
                    continue
                str_id = base64.b64encode(key_id).decode("ascii")
                updates[str_id] = bytes(key_data.SerializeToString())
                latest = str_id
            except Exception:
                continue

        if not updates:
            return

        await self.socket.auth.keys.set({"app-state-sync-key": updates})

        if latest:
            self.socket.auth.creds.my_app_state_key_id = latest
            await self.socket.events.emit("creds.update", self.socket.auth.creds)

        await self.socket.events.emit("app_state.keys", {"count": len(updates), "latest": latest})

    async def _handle_history_sync(self, notif: Any) -> None:
        """
        Download + process a HistorySyncNotification into `self.store`.
        """

        # Import lazily; big.
        from .proto import WAProto_pb2 as proto

        try:
            if notif.initialHistBootstrapInlinePayload:
                raw = inflate_zlib(bytes(notif.initialHistBootstrapInlinePayload))
            else:
                raw = await download_and_decrypt_media(
                    direct_path=str(notif.directPath),
                    media_key=bytes(notif.mediaKey),
                    media_type="md-msg-hist",
                )
                raw = inflate_zlib(raw)
            hs = proto.HistorySync()
            hs.ParseFromString(raw)
        except Exception as e:
            await self.socket.events.emit("history.sync_error", {"error": str(e)})
            return

        me = self.socket.auth.creds.me
        own_jids = (
            {normalized for jid in (me.id, me.lid) if (normalized := jid_normalized_user(jid))}
            if me
            else set()
        )

        # Upsert chats and messages.
        for conv in list(hs.conversations):
            jid = str(conv.id)
            name = conv.displayName or conv.name or conv.username or None
            if conv.pnJid and conv.lidJid:
                self._remember_jid_mapping(str(conv.pnJid), str(conv.lidJid))
            self.store.upsert_chat(
                ChatInfo(jid=jid, name=name, pn_jid=conv.pnJid or None, lid_jid=conv.lidJid or None)
            )
            pn_jid = str(conv.pnJid) if conv.pnJid else None
            lid_jid = str(conv.lidJid) if conv.lidJid else None
            if name and (self._is_user_like_jid(jid) or pn_jid or lid_jid):
                for j in (jid, pn_jid, lid_jid):
                    if j and self._is_user_like_jid(j):
                        self._upsert_contact_info(j, name=name, pn_jid=pn_jid, lid_jid=lid_jid)

            for hm in list(conv.messages):
                if not hm.HasField("message"):
                    continue
                wm = hm.message
                if not wm.HasField("key"):
                    continue
                chat_jid = wm.key.remoteJid or jid
                sender = wm.key.participant or None
                text = extract_message_text(wm.message) if wm.HasField("message") else None
                ts = int(wm.messageTimestamp or 0)
                mid = wm.key.id or ""
                self.store.add_message(
                    MessageInfo(
                        id=mid,
                        chat_jid=chat_jid,
                        sender_jid=sender,
                        timestamp_s=ts,
                        text=text,
                        from_me=bool(wm.key.fromMe),
                        raw=wm,
                    )
                )

        chats = [
            {
                "jid": str(conv.id),
                "name": conv.displayName or conv.name or conv.username or None,
            }
            for conv in hs.conversations
        ]
        contacts = [
            contact
            for conv in hs.conversations
            if self._is_user_like_jid(str(conv.id))
            if (contact := self.get_contact(str(conv.id))) is not None
        ]
        messages: list[WAMessage] = []
        for conv in hs.conversations:
            for history_message in conv.messages:
                if not history_message.HasField("message"):
                    continue
                web_message = history_message.message
                if not web_message.HasField("key") or not web_message.HasField("message"):
                    continue
                key = web_message.key
                messages.append(
                    WAMessage(
                        key=WAMessageKey(
                            remote_jid=key.remoteJid or str(conv.id),
                            id=key.id,
                            from_me=bool(key.fromMe),
                            participant=key.participant or None,
                        ),
                        message_timestamp=int(web_message.messageTimestamp or 0),
                        message=web_message.message,
                        push_name=web_message.pushName or None,
                        quoted_message=extract_quoted_message(
                            web_message.message,
                            chat_jid=key.remoteJid or str(conv.id),
                            own_jids=own_jids,
                        ),
                    )
                )
        await self.socket.events.emit("chats.upsert", chats)
        if contacts:
            await self.socket.events.emit("contacts.upsert", contacts)
        await self.socket.events.emit(
            "messaging-history.set",
            {
                "chats": chats,
                "contacts": contacts,
                "messages": messages,
                "is_latest": int(hs.progress or 0) >= 100,
                "progress": int(hs.progress or 0),
                "sync_type": int(hs.syncType),
            },
        )
        if int(hs.progress or 0) >= 100:
            await self.socket.events.emit(
                "messaging-history.status",
                {"sync_type": int(hs.syncType), "status": "complete", "explicit": True},
            )


async def make_wa_client(
    *,
    auth_folder: str | Path | None = None,
    auth_file: str | Path | None = None,
    auth_database: str | Path | None = None,
    config: SocketConfig | None = None,
    store_path: str | Path | None = None,
) -> WhatsAppClient:
    """Create a configured client and persist its device credentials automatically.

    The first call creates the device identity in ``auth_folder``; later calls load
    that same identity. The returned client is not connected until ``connect()``.
    """
    selected = sum(value is not None for value in (auth_folder, auth_file, auth_database))
    if selected > 1:
        raise ValueError("choose only one of auth_folder, auth_file, or auth_database")
    auth_state: AuthStatePersistence
    if auth_file is not None:
        client, auth_state = await WhatsAppClient.from_auth_file(
            auth_file, socket=config, store_path=store_path
        )
    elif auth_database is not None:
        client, auth_state = await WhatsAppClient.from_auth_database(
            auth_database, socket=config, store_path=store_path
        )
    else:
        client, auth_state = await WhatsAppClient.from_auth_folder(
            str(auth_folder or "./auth"),
            socket=config,
            store_path=str(store_path) if store_path else None,
        )

    async def save_creds(_creds: Any) -> None:
        await auth_state.save_creds()

    client.on("creds.update", save_creds)
    await auth_state.save_creds()
    return client
