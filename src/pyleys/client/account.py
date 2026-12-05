from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Mapping
from typing import Any, Literal

from ..exceptions import TransportError
from ..messages import WAMessage
from ..socket import CommunityMetadata, extract_community_metadata
from ..wabinary import S_WHATSAPP_NET
from ..wabinary.jid import jid_decode, jid_normalized_user
from ..wabinary.types import BinaryNode
from ._context import _ClientContext
from ._shared import _node_child, _node_children, _proto_message_key
from .models import ChatState


class _AccountMixin(_ClientContext):
    """Account methods for the public client facade."""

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
        from ..appstate.keys import expand_app_state_keys
        from ..appstate.lthash import WAPATCH_INTEGRITY
        from ..appstate.processor import HashState
        from ..crypto.aes import aes_encrypt_cbc_pkcs7
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        action.archiveChatAction.archived = archived
        if messages is not None:
            action.archiveChatAction.messageRange.CopyFrom(self._app_state_message_range(messages))
        await self._send_app_state_patch(
            "regular_low", ["archive", jid_normalized_user(jid) or jid], action, api_version=3
        )

    @staticmethod
    def _app_state_message_range(messages: list[WAMessage]) -> Any:
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        action.pinAction.pinned = pinned
        await self._send_app_state_patch(
            "regular_low", ["pin_v1", jid_normalized_user(jid) or jid], action, api_version=5
        )

    async def star_message(
        self, jid: str, message_id: str, *, from_me: bool, starred: bool = True
    ) -> None:
        from ..proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        action.starAction.starred = starred
        await self._send_app_state_patch(
            "regular_low",
            ["star", jid_normalized_user(jid) or jid, message_id, "1" if from_me else "0", "0"],
            action,
            api_version=2,
        )

    async def update_disable_link_previews_privacy(self, disabled: bool) -> None:
        from ..proto import WAProto_pb2 as proto

        action = proto.SyncActionValue()
        action.privacySettingDisableLinkPreviewsAction.isPreviewsDisabled = disabled
        await self._send_app_state_patch(
            "regular", ["setting_disableLinkPreviews"], action, api_version=8
        )

    async def add_or_edit_quick_reply(
        self, shortcut: str, message: str, *, timestamp: str | None = None
    ) -> str:
        """Create or update a WhatsApp quick reply and return its sync timestamp key."""
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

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
        from ..proto import WAProto_pb2 as proto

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
            res = await self.socket.auth.keys.get("tctoken", [j])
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
            await self._upsert_contact_info(target, img_url=url)

        return url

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
