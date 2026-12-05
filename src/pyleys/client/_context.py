from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable, Mapping
    from typing import Any, Literal, Protocol

    from ..auth.state import AuthenticationState
    from ..signal import SignalRepository
    from ..socket import WASocket
    from ..store import ChatInfo, ContactInfo, MessageInfo
    from ..wabinary.types import BinaryNode

    class _ClientStore(Protocol):
        def upsert_chat(self, chat: ChatInfo) -> object: ...

        def upsert_contact(self, contact: ContactInfo) -> object: ...

        def add_message(self, message: MessageInfo) -> object: ...

        def get_chat(self, jid: str) -> ChatInfo | None: ...

        def get_contact(self, jid: str) -> ContactInfo | None: ...

        def oldest_message(self, jid: str) -> MessageInfo | None: ...

        def find_message(self, jid: str, message_id: str) -> MessageInfo | None: ...

        def search_messages(
            self, query: str, *, chat_jid: str | None = None, limit: int = 50
        ) -> list[MessageInfo]: ...

    class _ClientContext(Protocol):
        auth: AuthenticationState
        socket: WASocket
        signal: SignalRepository
        store: _ClientStore
        _app_state_lock: asyncio.Lock
        _app_patch_lock: asyncio.Lock
        _jid_alt: dict[str, str]

        def _is_user_like_jid(self, jid: str | None) -> bool: ...

        def _remember_jid_mapping(self, a: str, b: str) -> None: ...

        def _alt_jid_preserve_device(self, jid: str) -> str | None: ...

        def _seed_jid_alternates_from_creds(self) -> None: ...

        def _seed_jid_alternates_from_store(self) -> None: ...

        async def _store_write(self, operation: Callable[..., object], *args: Any) -> None: ...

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
        ) -> None: ...

        def get_contact(self, jid: str) -> ContactInfo | None: ...

        async def _send_peer_message(self, message: Any) -> None: ...

        async def _on_message_stanza(self, stanza: BinaryNode) -> None: ...

        async def _handle_app_state_sync_key_share(self, share: Any) -> None: ...

        async def _handle_history_sync(self, notification: Any) -> None: ...

        async def _handle_newsletter_stanza(self, stanza: BinaryNode) -> None: ...

        async def _group_query(
            self, jid: str, action: Literal["get", "set"], content: list[BinaryNode]
        ) -> BinaryNode: ...

        async def _wmex_query(
            self, variables: Mapping[str, Any], query_id: str, data_path: str
        ) -> Any: ...

        async def resync_app_state(
            self,
            *,
            collections: list[str] | None = None,
            validate_macs: bool = True,
            fallback_on_mac_mismatch: bool = True,
            timeout_s: float = 60.0,
            max_attempts: int = 6,
        ) -> None: ...

else:

    class _ClientStore:
        pass

    class _ClientContext:
        pass
