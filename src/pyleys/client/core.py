from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, Literal, ParamSpec, Self, TypeVar, overload

from ..auth.backends import SingleFileAuthState, SQLiteAuthState
from ..auth.state import AuthenticationState
from ..auth.store import MultiFileAuthState
from ..messages import MessageUpsert
from ..signal import SignalRepository
from ..socket import ConnectionUpdate, SocketConfig, WASocket
from ..store import ChatInfo, ContactInfo, InMemoryStore, MessageInfo, SQLiteStore
from ..types import DecryptedMessage, EventHandler, MediaUpdate
from ..utils.asyncio import cancel_suppress
from ..utils.events import Listener
from ..wabinary.jid import jid_decode, jid_encode, jid_normalized_user
from ..wabinary.types import BinaryNode
from ._context import _ClientContext
from .models import ClientConfig

P = ParamSpec("P")
R = TypeVar("R")


class _ClientCore(_ClientContext):
    """Core methods for the public client facade."""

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
        self._message_queue: asyncio.Queue[BinaryNode | None] = asyncio.Queue(maxsize=64)
        self._message_worker: asyncio.Task[None] | None = None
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
        config: SocketConfig | None = None,
        store_path: str | None = None,
    ) -> tuple[Self, MultiFileAuthState]:
        """
        Convenience constructor using a Baileys-like multi-file auth folder.

        Returns `(client, auth_state)` so callers can `await auth_state.save_creds()` on updates.
        """

        auth_dir = Path(folder).expanduser().resolve()
        auth_state = await MultiFileAuthState.load(str(auth_dir))
        auth = AuthenticationState(creds=auth_state.creds, keys=auth_state.keys)
        client_config = ClientConfig(socket=config or SocketConfig())
        store = await asyncio.to_thread(SQLiteStore, store_path or (auth_dir / "pyleys.sqlite3"))
        return cls(auth=auth, config=client_config, store=store), auth_state

    @classmethod
    async def from_auth_file(
        cls,
        path: str | Path,
        *,
        config: SocketConfig | None = None,
        store_path: str | Path | None = None,
    ) -> tuple[Self, SingleFileAuthState]:
        """Load credentials and Signal keys from one JSON file."""
        auth_state = await SingleFileAuthState.load(path)
        auth = AuthenticationState(creds=auth_state.creds, keys=auth_state.keys)
        default_store = Path(path).expanduser().with_name("pyleys.sqlite3")
        store = await asyncio.to_thread(SQLiteStore, store_path or default_store)
        client_config = ClientConfig(socket=config or SocketConfig())
        return cls(auth=auth, config=client_config, store=store), auth_state

    @classmethod
    async def from_auth_database(
        cls,
        path: str | Path,
        *,
        config: SocketConfig | None = None,
        store_path: str | Path | None = None,
    ) -> tuple[Self, SQLiteAuthState]:
        """Load credentials and Signal keys from a SQLite database."""
        auth_state = await SQLiteAuthState.load(path)
        auth = AuthenticationState(creds=auth_state.creds, keys=auth_state.keys)
        store = await asyncio.to_thread(SQLiteStore, store_path or path)
        client_config = ClientConfig(socket=config or SocketConfig())
        return cls(auth=auth, config=client_config, store=store), auth_state

    async def connect(self) -> None:
        """Connect and authenticate the WebSocket using the loaded auth state."""
        await self.socket.connect()

    async def request_pairing_code(
        self, phone_number: str, /, *, safety: bool = False
    ) -> str | None:
        """Request a linked-device pairing code for an international phone number.

        Call after ``connect()``. The returned code is entered in WhatsApp's
        linked-device flow. Returns `None` when the auth state is already linked.
        """
        if safety:
            return await self._safety_request_pairing_code(phone_number)
        return await self.socket.request_pairing_code(phone_number)

    async def _safety_request_pairing_code(self, phone_number: str, /) -> str | None:
        """Request a linked-device pairing code for an international phone number.

        Call after ``connect()``. Returns a code only for a fresh, unlinked auth state.
        """
        if self.auth.creds.registered or self.auth.creds.me is not None:
            return None
        return await self.socket.request_pairing_code(phone_number)

    async def disconnect(self) -> None:
        """Close the WebSocket and stop background connection tasks."""
        try:
            await self.socket.close()
        finally:
            await cancel_suppress(self._message_worker)
            self._message_worker = None
            while True:
                try:
                    self._message_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                else:
                    self._message_queue.task_done()

    async def destroy(self) -> None:
        """Permanently close this client and release socket listeners."""
        await self.disconnect()
        await self.socket.destroy()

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

    @property
    def event_queue_size(self) -> int:
        """Number of public event batches currently waiting for dispatch."""
        return self.socket.events.queue_size

    async def flush(self) -> bool:
        """End one buffer scope and enqueue its consolidated event batch, if ready."""
        return await self.socket.events.flush()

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
        queue: asyncio.Queue[MessageUpsert] = asyncio.Queue(maxsize=64)

        async def enqueue(upsert: MessageUpsert) -> None:
            await queue.put(upsert)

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

    async def _schedule_message_stanza(self, stanza: BinaryNode) -> None:
        if self._message_worker is None or self._message_worker.done():
            self._message_worker = self.socket.events.spawn(
                self._message_worker_loop(),
                listener="messages.upsert",
                value=None,
                name="pyleys.message_worker",
            )
        await self._message_queue.put(stanza)

    async def _message_worker_loop(self) -> None:
        while True:
            stanza = await self._message_queue.get()
            try:
                if stanza is None:
                    return
                await self._on_message_stanza(stanza)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self.socket.events.report_error("messages.upsert", stanza, exc)
            finally:
                self._message_queue.task_done()

    def _remember_jid_mapping(self, a: str, b: str) -> None:
        a_norm = jid_normalized_user(a) or a
        b_norm = jid_normalized_user(b) or b
        if not a_norm or not b_norm or a_norm == b_norm:
            return
        self._jid_alt[a_norm] = b_norm
        self._jid_alt[b_norm] = a_norm
        self.signal.remember_lid_mapping(a_norm, b_norm)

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

    async def _store_write(self, operation: Callable[..., Any], *args: Any) -> None:
        result = operation(*args)
        if inspect.isawaitable(result):
            await result

    async def _upsert_contact_info(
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
        await self._store_write(
            self.store.upsert_contact,
            ContactInfo(
                jid=base,
                name=name or None,
                notify=notify or None,
                pn_jid=pn_jid or None,
                lid_jid=lid_jid or None,
                img_url=img_url or None,
                status=status if status is not None else None,
            ),
        )
        alt = self._jid_alt.get(base)
        if alt:
            await self._store_write(
                self.store.upsert_contact,
                ContactInfo(
                    jid=alt,
                    name=name or None,
                    notify=notify or None,
                    pn_jid=pn_jid or None,
                    lid_jid=lid_jid or None,
                    img_url=img_url or None,
                    status=status if status is not None else None,
                ),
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
