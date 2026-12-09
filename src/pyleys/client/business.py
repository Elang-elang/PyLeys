from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any, Literal

from google.protobuf.message import DecodeError as ProtobufDecodeError

from ..exceptions import TransportError
from ..messages import (
    MessageUpsert,
    WAMessage,
    WAMessageKey,
    extract_message_text,
    extract_quoted_message,
)
from ..store import ChatInfo, MessageInfo
from ..wabinary import S_WHATSAPP_NET
from ..wabinary.jid import jid_normalized_user
from ..wabinary.types import BinaryNode
from ._context import _ClientContext
from ._shared import _node_child, _node_children
from .models import NewsletterMetadata, newsletter_metadata_from_payload


class _BusinessMixin(_ClientContext):
    """Business methods for the public client facade."""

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
        return newsletter_metadata_from_payload(result)

    async def newsletter_create(
        self, name: str, description: str | None = None
    ) -> NewsletterMetadata:
        """Create a newsletter and return WhatsApp's metadata payload."""
        result = await self._wmex_query(
            {"input": {"name": name, "description": description}},
            "8823471724422422",
            "xwa2_newsletter_create",
        )
        metadata = newsletter_metadata_from_payload(result)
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
            BinaryNode(tag="limit", attrs={}, content=str(limit).encode()),
            BinaryNode(tag="width", attrs={}, content=b"100"),
            BinaryNode(tag="height", attrs={}, content=b"100"),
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
                            BinaryNode(
                                tag="collection_limit", attrs={}, content=str(limit).encode()
                            ),
                            BinaryNode(tag="item_limit", attrs={}, content=str(limit).encode()),
                            BinaryNode(tag="width", attrs={}, content=b"100"),
                            BinaryNode(tag="height", attrs={}, content=b"100"),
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

    async def _handle_newsletter_stanza(self, stanza: BinaryNode) -> None:
        """Decode plaintext newsletter posts and forward channel update events."""
        from_jid = stanza.attrs.get("from")
        if not from_jid:
            return
        author = stanza.attrs.get("participant")
        from ..proto import WAProto_pb2 as proto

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
            except (AttributeError, TypeError, ValueError, ProtobufDecodeError) as error:
                await self.socket.events.emit(
                    "newsletter.message_error", {"id": from_jid, "error": str(error)}
                )
                continue

            quoted_message = extract_quoted_message(message, chat_jid=from_jid)
            item = WAMessage(
                key=WAMessageKey(
                    remote_jid=from_jid,
                    id=message_id,
                    from_me=False,
                    server_id=child.attrs.get("server_id"),
                ),
                message_timestamp=timestamp_s,
                message=message,
                quoted_message=quoted_message,
            )
            await self._store_write(self.store.upsert_chat, ChatInfo(jid=from_jid))
            await self._store_write(
                self.store.add_message,
                MessageInfo(
                    id=message_id,
                    chat_jid=from_jid,
                    sender_jid=author,
                    timestamp_s=timestamp_s,
                    text=extract_message_text(message),
                    from_me=False,
                    raw=message,
                ),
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
