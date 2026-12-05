from __future__ import annotations

import asyncio
import base64
import binascii
import time
import zlib
from typing import Any

from google.protobuf.message import DecodeError as ProtobufDecodeError
from google.protobuf.message import EncodeError as ProtobufEncodeError

from ..exceptions import MediaDownloadError, MediaRetryError, PyLeysError
from ..media import download_and_decrypt_media, inflate_zlib
from ..messages import WAMessage, WAMessageKey, extract_message_text, extract_quoted_message
from ..store import ChatInfo, MessageInfo
from ..wabinary import S_WHATSAPP_NET
from ..wabinary.jid import jid_decode, jid_normalized_user
from ..wabinary.types import BinaryNode
from ._context import _ClientContext


class _SyncMixin(_ClientContext):
    """Sync methods for the public client facade."""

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
        from ..proto import WAProto_pb2 as proto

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
        if from_me is None:
            k = getattr(oldest.raw, "key", None)
            fm = getattr(k, "fromMe", None) if k is not None else None
            if isinstance(fm, bool):
                from_me = fm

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

        from ..appstate.keys import expand_app_state_keys
        from ..appstate.processor import (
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
        from ..appstate.sync import ALL_WA_PATCH_NAMES, extract_syncd_patches

        # Import lazily; big.
        from ..proto import WAProto_pb2 as proto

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
                    got = await self.socket.auth.keys.get("app-state-sync-version", [name])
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
                                    except ProtobufDecodeError:
                                        # Defensive: some servers may compress; try zlib.
                                        snap.ParseFromString(inflate_zlib(data))
                                    snapshot = snap
                            except (
                                ProtobufDecodeError,
                                TypeError,
                                ValueError,
                                OSError,
                                zlib.error,
                                MediaDownloadError,
                                MediaRetryError,
                            ):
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
                            except ProtobufDecodeError:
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

                    except PyLeysError as e:
                        is_mac_mismatch = isinstance(
                            e,
                            (
                                SnapshotMACMismatch,
                                PatchSnapshotMACMismatch,
                                PatchMACMismatch,
                                MismatchingContentMAC,
                                MismatchingIndexMAC,
                            ),
                        )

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
        from ..proto import WAProto_pb2 as proto

        req = proto.Message.AppStateSyncKeyRequest()
        added = 0
        for kid_b64 in key_ids_b64:
            try:
                raw = base64.b64decode(kid_b64.encode("ascii"), validate=True)
            except (binascii.Error, UnicodeEncodeError, ValueError):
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

        idx = list(getattr(mutation, "index", []) or [])

        chat_id: str | None = None
        if len(idx) >= 2:
            cand = str(idx[1] or "")
            if cand and "@" in cand:
                chat_id = cand

        if chat_id:
            # Ensure it appears in the chat list.
            await self._store_write(self.store.upsert_chat, ChatInfo(jid=chat_id))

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
                        await self._upsert_contact_info(j, name=name, pn_jid=pn, lid_jid=lid)
                        contact = self.get_contact(j)
                        if contact:
                            await self.socket.events.emit(
                                "contacts.update" if existed else "contacts.upsert", [contact]
                            )
                        # For 1:1 chats, also use the contact name as chat name.
                        existing = self.store.get_chat(j)
                        if (existing is None or not existing.name) and name:
                            await self._store_write(
                                self.store.upsert_chat,
                                ChatInfo(jid=j, name=name, pn_jid=pn, lid_jid=lid),
                            )
        except (AttributeError, TypeError, ValueError):
            pass

        # LidContactAction (names for LID-only contacts)
        try:
            if action.HasField("lidContactAction") and chat_id and self._is_user_like_jid(chat_id):
                lca = action.lidContactAction
                name = str(lca.fullName or lca.firstName or "") or None
                if name:
                    existed = self.store.get_contact(chat_id) is not None
                    await self._upsert_contact_info(chat_id, name=name)
                    contact = self.get_contact(chat_id)
                    if contact:
                        await self.socket.events.emit(
                            "contacts.update" if existed else "contacts.upsert", [contact]
                        )
                    existing = self.store.get_chat(chat_id)
                    if existing is None or not existing.name:
                        await self._store_write(
                            self.store.upsert_chat, ChatInfo(jid=chat_id, name=name)
                        )
        except (AttributeError, TypeError, ValueError):
            pass

        # pnForLidChatAction carries LID->PN mapping.
        try:
            if action.HasField("pnForLidChatAction") and chat_id:
                pn = str(action.pnForLidChatAction.pnJid or "") or None
                if pn:
                    self._remember_jid_mapping(pn, chat_id)
                    await self._store_write(
                        self.store.upsert_chat, ChatInfo(jid=chat_id, pn_jid=pn)
                    )
                    await self.socket.events.emit("lid-mapping.update", {"lid": chat_id, "pn": pn})
        except (AttributeError, TypeError, ValueError):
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
        except (AttributeError, TypeError, ValueError):
            pass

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
            except (AttributeError, TypeError, ValueError, ProtobufEncodeError):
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
        from ..proto import WAProto_pb2 as proto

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
        except (
            ProtobufDecodeError,
            TypeError,
            ValueError,
            OSError,
            zlib.error,
            MediaDownloadError,
            MediaRetryError,
        ) as e:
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
            await self._store_write(
                self.store.upsert_chat,
                ChatInfo(
                    jid=jid, name=name, pn_jid=conv.pnJid or None, lid_jid=conv.lidJid or None
                ),
            )
            pn_jid = str(conv.pnJid) if conv.pnJid else None
            lid_jid = str(conv.lidJid) if conv.lidJid else None
            if name and (self._is_user_like_jid(jid) or pn_jid or lid_jid):
                for j in (jid, pn_jid, lid_jid):
                    if j and self._is_user_like_jid(j):
                        await self._upsert_contact_info(
                            j, name=name, pn_jid=pn_jid, lid_jid=lid_jid
                        )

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
                await self._store_write(
                    self.store.add_message,
                    MessageInfo(
                        id=mid,
                        chat_jid=chat_jid,
                        sender_jid=sender,
                        timestamp_s=ts,
                        text=text,
                        from_me=bool(wm.key.fromMe),
                        raw=wm,
                    ),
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
