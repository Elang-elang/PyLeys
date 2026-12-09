from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.client
import json
import mimetypes
import os
import secrets
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import warnings
from collections.abc import AsyncIterator, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Unpack, cast, overload

from google.protobuf.message import DecodeError as ProtobufDecodeError

from ..crypto.aes import aes_decrypt_gcm, aes_encrypt_gcm
from ..crypto.hkdf import hkdf_sha256
from ..defaults import DEFAULT_ORIGIN, STATUS_JID
from ..exceptions import (
    AppStateError,
    MediaDownloadError,
    MediaRetryError,
    MediaUploadError,
    SendRejectedError,
    SignalError,
)
from ..media import (
    DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
    EncryptedMedia,
    add_sticker_metadata,
    build_upload_url,
    download_and_decrypt_media_stream,
    parse_upload_response,
    url_from_direct_path,
)
from ..media.core import EncryptedMediaFile, download_to_temp_file, encrypt_media_file
from ..media.ffmpeg import ffmpeg_available, generate_waveform, normalize_media, probe_duration
from ..messages import (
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
from ..messages.wa_message import normalize_message_content
from ..store import ChatInfo, MessageInfo
from ..types import MessageContent, RelayOptions, SendOptions
from ..wabinary import S_WHATSAPP_NET
from ..wabinary.jid import jid_decode, jid_encode, jid_normalized_user
from ..wabinary.types import BinaryNode
from ._context import _ClientContext
from ._shared import (
    _content_context_info,
    _list_biz_node,
    _native_flow_biz_node,
    _native_flow_button,
    _populate_proto_message,
    _proto_message_key,
    _quoted_message_parts,
)
from .models import MediaUpload

_MEDIA_TEMP_PATHS: ContextVar[list[Path] | None] = ContextVar(
    "pyleys_media_temp_paths", default=None
)
_MESSAGE_ASSOCIATION: ContextVar[Mapping[str, Any] | None] = ContextVar(
    "pyleys_message_association", default=None
)
_NEWSLETTER_MEDIA: ContextVar[tuple[str, str] | None] = ContextVar(
    "pyleys_newsletter_media", default=None
)
_NEWSLETTER_MUTATION: ContextVar[tuple[str, WAMessageKey] | None] = ContextVar(
    "pyleys_newsletter_mutation", default=None
)

if TYPE_CHECKING:
    from ..proto.WAProto_pb2 import Message as WAProtoMessage
    from ..proto.WAProto_pb2 import WebMessageInfo as WAWebMessageInfo
    from ..signal.repository import PreKeyBundle
else:
    from google.protobuf.message import Message as WAProtoMessage

    WAWebMessageInfo = WAProtoMessage


class _MessageMixin(_ClientContext):
    """Messages methods for the public client facade."""

    def _remember_media_temp(self, path: Path) -> None:
        paths = _MEDIA_TEMP_PATHS.get()
        if paths is not None:
            paths.append(path)

    async def _small_media_bytes(self, data: bytes | Path) -> bytes | None:
        if isinstance(data, bytes):
            return data
        if data.stat().st_size > 8 * 1024 * 1024:
            return None
        return await asyncio.to_thread(data.read_bytes)

    async def _load_media_input(self, value: Any) -> bytes | Path:
        if isinstance(value, (bytes, bytearray, memoryview)):
            return value if isinstance(value, bytes) else bytes(value)
        if isinstance(value, str) and value.startswith(("https://", "http://")):
            path = await download_to_temp_file(value)
            self._remember_media_temp(path)
            return path
        if isinstance(value, (str, Path)):
            return Path(value).expanduser()
        raise TypeError("media must be bytes, a path, or an HTTP(S) URL")

    async def _normalize_send_media(
        self,
        data: bytes | Path,
        *,
        target: Literal["image", "voice_note", "video", "sticker", "sticker_audio"],
        animated: bool = False,
    ) -> tuple[bytes | Path, bool, bool]:
        available = ffmpeg_available()
        normalized = await normalize_media(data, target=target, animated=animated)
        changed = normalized is not data
        if changed and isinstance(normalized, Path):
            self._remember_media_temp(normalized)
        return normalized, changed, available

    async def _encrypt_upload_source(
        self, data: bytes | Path, *, media_type: str, timeout_s: float
    ) -> tuple[EncryptedMediaFile, MediaUpload]:
        source_path: Path
        temporary_source = False
        if isinstance(data, Path):
            source_path = data
        else:

            def write_source() -> Path:
                fd, name = tempfile.mkstemp(prefix="pyleys-source-", suffix=".media")
                path = Path(name)
                try:
                    with os.fdopen(fd, "wb") as source_file:
                        source_file.write(data)
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
                return path

            source_path = await asyncio.to_thread(write_source)
            temporary_source = True
        try:
            encrypted = await asyncio.to_thread(
                encrypt_media_file, source_path, media_type=media_type
            )
            try:
                uploaded = await self._upload_encrypted_media(
                    media_type=media_type, enc=encrypted, timeout_s=timeout_s
                )
                return encrypted, uploaded
            finally:
                encrypted.enc_path.unlink(missing_ok=True)
        finally:
            if temporary_source:
                source_path.unlink(missing_ok=True)

    async def _prepare_media_upload(
        self,
        jid: str,
        data: bytes | Path,
        *,
        media_type: str,
        timeout_s: float,
    ) -> tuple[EncryptedMediaFile | None, MediaUpload]:
        if jid.endswith("@newsletter"):
            upload = await self._upload_newsletter_media(
                data, media_type=media_type, timeout_s=timeout_s
            )
            _NEWSLETTER_MEDIA.set((media_type, upload.handle or ""))
            return None, upload
        return await self._encrypt_upload_source(data, media_type=media_type, timeout_s=timeout_s)

    @staticmethod
    def _set_media_upload_fields(
        message: Any, encrypted: EncryptedMediaFile | None, upload: MediaUpload
    ) -> None:
        message.url = upload.media_url
        message.directPath = upload.direct_path
        message.fileSha256 = encrypted.file_sha256 if encrypted else (upload.file_sha256 or b"")
        message.fileLength = encrypted.file_length if encrypted else (upload.file_length or 0)
        message.mediaKeyTimestamp = int(time.time())
        if encrypted:
            message.mediaKey = encrypted.media_key
            message.fileEncSha256 = encrypted.file_enc_sha256

    async def _upload_newsletter_media(
        self, data: bytes | Path, *, media_type: str, timeout_s: float
    ) -> MediaUpload:
        temporary_source = isinstance(data, bytes)
        if isinstance(data, Path):
            source_path = data
        else:
            payload = data

            def write_source() -> Path:
                fd, name = tempfile.mkstemp(prefix="pyleys-newsletter-", suffix=".media")
                path = Path(name)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(payload)
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
                return path

            source_path = await asyncio.to_thread(write_source)

        try:
            assert isinstance(source_path, Path)
            digest = await asyncio.to_thread(self._sha256_file, source_path)
            info = await self.socket.refresh_media_conn(force=False)
            hosts = info.hosts or []
            if not hosts:
                from ..socket import MediaHost

                hosts = [MediaHost(hostname="mmg.whatsapp.net")]

            last_error: Exception | None = None
            for attempt in range(2):
                for host in hosts:
                    size = source_path.stat().st_size
                    if (
                        host.max_content_length_bytes is not None
                        and size > host.max_content_length_bytes
                    ):
                        continue
                    url = build_upload_url(
                        hostname=host.hostname,
                        auth=info.auth,
                        media_type=media_type,
                        file_enc_sha256=digest,
                        newsletter=True,
                    )
                    try:
                        body = await asyncio.to_thread(
                            self._upload_media_post_file,
                            url,
                            source_path,
                            timeout_s=timeout_s,
                        )
                        response = parse_upload_response(body)
                        direct_path = response.get("direct_path")
                        media_url = response.get("url")
                        handle = response.get("handle")
                        if not isinstance(direct_path, str) or not direct_path:
                            raise MediaUploadError("newsletter upload omitted direct_path")
                        if not isinstance(handle, str) or not handle:
                            raise MediaUploadError("newsletter upload omitted handle")
                        if not isinstance(media_url, str) or not media_url:
                            media_url = url_from_direct_path(direct_path)
                        return MediaUpload(
                            media_url=media_url,
                            direct_path=direct_path,
                            handle=handle,
                            file_sha256=digest,
                            file_length=size,
                        )
                    except (
                        MediaUploadError,
                        urllib.error.URLError,
                        OSError,
                        TimeoutError,
                        ValueError,
                        UnicodeError,
                        http.client.HTTPException,
                    ) as exc:
                        last_error = exc
                if attempt == 0:
                    info = await self.socket.refresh_media_conn(force=True)
                    hosts = info.hosts or hosts
            raise MediaUploadError(
                str(last_error) if last_error else "newsletter media upload failed"
            )
        finally:
            if temporary_source:
                source_path.unlink(missing_ok=True)

    @staticmethod
    def _sha256_file(path: Path) -> bytes:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(64 * 1024):
                digest.update(chunk)
        return digest.digest()

    async def send_message(
        self,
        jid: str,
        content: MessageContent,
        send_options: SendOptions | None = None,
        **kw_send_options: Unpack[SendOptions],
    ) -> str:
        paths: list[Path] = []
        token = _MEDIA_TEMP_PATHS.set(paths)
        newsletter_token = _NEWSLETTER_MEDIA.set(None)
        mutation = None
        if isinstance(content, Mapping):
            mapping_content = cast(Mapping[str, Any], content)
            if isinstance(mapping_content.get("delete"), WAMessageKey):
                mutation = ("delete", mapping_content["delete"])
            elif isinstance(mapping_content.get("edit"), Mapping) and isinstance(
                mapping_content["edit"].get("key"), WAMessageKey
            ):
                mutation = ("edit", mapping_content["edit"]["key"])
        mutation_token = _NEWSLETTER_MUTATION.set(mutation)
        association = kw_send_options.get("association")
        if association is None and send_options is not None:
            association = send_options.get("association")
        if association is None and isinstance(content, Mapping):
            association = cast(Mapping[str, Any], content).get("association")
        association_token = _MESSAGE_ASSOCIATION.set(association)
        try:
            return await self._send_message_impl(
                jid, content, send_options=send_options, **kw_send_options
            )
        finally:
            _NEWSLETTER_MUTATION.reset(mutation_token)
            _NEWSLETTER_MEDIA.reset(newsletter_token)
            _MESSAGE_ASSOCIATION.reset(association_token)
            _MEDIA_TEMP_PATHS.reset(token)
            for path in paths:
                path.unlink(missing_ok=True)

    async def relay_message(
        self,
        jid: str,
        message: WAProtoMessage,
        options: RelayOptions | None = None,
        **kw_options: Unpack[RelayOptions],
    ) -> str:
        """Relay an already-built WAProto message, parallel to Baileys ``relayMessage``."""
        if not isinstance(message, WAProtoMessage):
            raise TypeError("message must be a WAProto Message")
        relay_options = cast(RelayOptions, {**(options or {}), **kw_options})
        allowed = {
            "quoted",
            "fanout",
            "include_phash",
            "wait_ack",
            "timeout_s",
            "mentions",
            "view_once",
            "status_jid_list",
            "additional_nodes",
            "association",
        }
        unknown = set(relay_options) - allowed
        if unknown:
            raise TypeError(f"unsupported relay options: {', '.join(sorted(unknown))}")
        return await self._send_proto_message(
            jid,
            message,
            stanza_type="text",
            enc_extra_attrs=None,
            quoted=relay_options.get("quoted"),
            fanout=relay_options.get("fanout", True),
            include_phash=relay_options.get("include_phash", False),
            wait_ack=relay_options.get("wait_ack", False),
            timeout_s=relay_options.get("timeout_s", 15.0),
            mentions=relay_options.get("mentions"),
            view_once=relay_options.get("view_once", False),
            status_jid_list=relay_options.get("status_jid_list"),
            additional_nodes=relay_options.get("additional_nodes"),
            association=relay_options.get("association"),
        )

    async def _send_message_impl(
        self,
        jid: str,
        content: MessageContent,
        send_options: SendOptions | None = None,
        **kw_send_options: Unpack[SendOptions],
    ) -> str:
        """Build and send a message through one Baileys-style entry point.

        Examples: ``send_message(jid, {"text": "hello"})`` or
        ``send_message(jid, {"image": data, "caption": "..."})``. The payload
        accepts one of the exported ``MessageContent`` variants; send options are
        annotated by ``SendOptions``. Pass ``quoted=message`` to send a reply.
        Returns the generated message ID.
        """
        if isinstance(content, Mapping):
            content_map = dict(content)
        else:
            raise TypeError("content must be a message mapping with exactly one message type")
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
            "location",
            "contact",
            "contacts",
        )
        selected = [kind for kind in kinds if kind in content_map]
        if "sticker" in selected and "audio" in selected:
            selected.remove("audio")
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
        association = options.pop("association", None)
        if association is not None and not isinstance(association, Mapping):
            raise TypeError("association must be a mapping")
        if jid.endswith("@newsletter") and kind == "product":
            raise ValueError("product messages are not supported in newsletters")
        if jid.endswith("@newsletter") and options.get("view_once"):
            raise ValueError("view-once media is not supported in newsletters")
        if isinstance(association, Mapping) and association.get("type") in {
            "HD",
            "HEVC_VIDEO_DUAL_UPLOAD",
        }:
            if kind not in {"image", "video"} or options.get("view_once"):
                raise ValueError("HD associations require a non-view-once image or video")
            if jid == STATUS_JID or jid.endswith("@broadcast"):
                raise ValueError("HD associations are not supported for status or broadcasts")
            if association.get("type") == "HEVC_VIDEO_DUAL_UPLOAD" and kind != "video":
                raise ValueError("HEVC_VIDEO_DUAL_UPLOAD requires video content")
            if options.get("gif_playback"):
                raise ValueError("HD associations are not supported for GIF videos")

        common = cast(
            RelayOptions,
            {
                "quoted": options.pop("quoted", None),
                "fanout": options.pop("fanout", True),
                "include_phash": options.pop("include_phash", False),
                "wait_ack": options.pop("wait_ack", False),
                "timeout_s": options.pop("timeout_s", 15.0),
            },
        )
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
        # The selected-kind allowlist validates these dynamic fields before dispatch.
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
                "is_lottie",
                "accessibility_label",
                "creator",
                "name_pack",
                "ai_creator",
                "emojis",
                "pack_id",
                "audio",
                "seconds",
                "waveform",
                "width",
                "height",
                "png_thumbnail",
                "upload_timeout_s",
            },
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
            from ..proto import WAProto_pb2 as proto

            message = proto.Message()
            _populate_proto_message(message.eventMessage, value)
            message.messageContextInfo.messageSecret = secrets.token_bytes(32)
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **cast(Any, common)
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
            from ..proto import WAProto_pb2 as proto

            message = proto.Message()
            _populate_proto_message(message.eventInviteMessage, value)
            message.messageContextInfo.messageSecret = secrets.token_bytes(32)
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **cast(Any, common)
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
            if not isinstance(image, (bytes, bytearray, memoryview, Path, str)):
                raise TypeError("product.product_image must be bytes, a path, or an HTTP(S) URL")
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
            from ..proto import WAProto_pb2 as proto

            message = proto.Message()
            product_message = message.productMessage
            _populate_proto_message(product_message.product, product_values)
            if catalog is not None:
                _populate_proto_message(product_message.catalog, catalog)
            image_hint = urllib.parse.urlparse(str(image)).path
            options["mimetype"] = mimetype or mimetypes.guess_type(image_hint)[0] or "image/jpeg"
            image_data = await self._load_media_input(image)
            image_data, changed, available = await self._normalize_send_media(
                image_data, target="image"
            )
            if changed or available:
                options["mimetype"] = "image/jpeg"
            encrypted, uploaded = await self._encrypt_upload_source(
                image_data, media_type="image", timeout_s=upload_timeout_s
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
                jid, message, stanza_type="text", enc_extra_attrs=None, **cast(Any, common)
            )

        if kind == "raw_message":
            if not isinstance(value, WAProtoMessage):
                raise TypeError("raw_message content must be a WAProto Message")
            return await self._send_proto_message(
                jid, value, stanza_type="text", enc_extra_attrs=None, **cast(Any, common)
            )
        if kind == "text":
            if not isinstance(value, str):
                raise TypeError("text content must be a string")
            return await self._send_text_payload(jid, value, mentions=mentions, **cast(Any, common))
        if kind in {"reaction", "edit", "delete"}:
            from ..proto import WAProto_pb2 as proto

            if kind == "delete":
                if not isinstance(value, WAMessageKey):
                    raise TypeError("delete content must be a WAMessageKey")
                target = value
                text = ""
            else:
                if not isinstance(value, Mapping) or not isinstance(value.get("key"), WAMessageKey):
                    raise TypeError(f"{kind} content requires a WAMessageKey")
                target = value["key"]
                text = str(value.get("text", ""))

            message = proto.Message()
            if kind == "reaction":
                message.reactionMessage.key.CopyFrom(_proto_message_key(proto, target))
                message.reactionMessage.text = text
                message.reactionMessage.senderTimestampMs = int(time.time() * 1000)
            else:
                message.protocolMessage.key.CopyFrom(_proto_message_key(proto, target))
                message.protocolMessage.type = (
                    proto.Message.ProtocolMessage.Type.MESSAGE_EDIT
                    if kind == "edit"
                    else proto.Message.ProtocolMessage.Type.REVOKE
                )
                if kind == "edit":
                    message.protocolMessage.editedMessage.conversation = text
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **cast(Any, common)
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
            from ..proto import WAProto_pb2 as proto

            message = proto.Message()
            message.pinInChatMessage.key.CopyFrom(_proto_message_key(proto, value))
            message.pinInChatMessage.type = pin_type
            message.pinInChatMessage.senderTimestampMs = int(time.time() * 1000)
            message.messageContextInfo.messageAddOnDurationInSecs = pin_time if pin_type == 1 else 0
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **cast(Any, common)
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
            from ..proto import WAProto_pb2 as proto

            message = proto.Message()
            message.messageContextInfo.messageSecret = secrets.token_bytes(32)
            field = "pollCreationMessageV3" if selectable == 1 else "pollCreationMessage"
            poll = getattr(message, field)
            poll.name = name
            poll.selectableOptionsCount = selectable
            for choice in choices:
                poll.options.add().optionName = choice
            return await self._send_proto_message(
                jid, message, stanza_type="text", enc_extra_attrs=None, **cast(Any, common)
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
            from ..proto import WAProto_pb2 as proto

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
                **cast(Any, common),
            )
        if kind == "location":
            if not isinstance(value, Mapping):
                raise TypeError("location content must be a mapping")
            options = {**value, **cast(Any, options)}
            return await self._send_location_payload(jid, **cast(Any, options), **cast(Any, common))
        if kind == "contact":
            if not isinstance(value, Mapping):
                raise TypeError("contact content must be a mapping")
            options = {**value, **cast(Any, options)}
            return await self._send_contact_payload(jid, **cast(Any, options), **cast(Any, common))
        if kind == "contacts":
            if not isinstance(value, list) or not all(
                isinstance(item, (list, tuple))
                and len(item) == 2
                and all(isinstance(part, str) for part in item)
                for item in value
            ):
                raise TypeError("contacts content must be a list of (display_name, vcard) pairs")
            return await self._send_contacts_payload(
                jid,
                cast(list[tuple[str, str]], value),
                **cast(Any, options),
                **cast(Any, common),
            )

        if kind in {
            "image",
            "audio",
            "voice_note",
            "video",
            "document",
            "sticker",
        } and not isinstance(value, (bytes, bytearray, memoryview, Path, str)):
            raise TypeError(f"{kind} content must be bytes, a path, or an HTTP(S) URL")
        ptt = options.get("ptt", False) if kind == "audio" else False
        if not isinstance(ptt, bool):
            raise TypeError("ptt must be a bool")
        media_kind = "voice_note" if ptt else kind
        if isinstance(value, (Path, str)):
            path_hint = urllib.parse.urlparse(str(value)).path
            guessed_mimetype = mimetypes.guess_type(path_hint)[0]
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
                options.setdefault("filename", Path(path_hint).name)
        data = await self._load_media_input(value)
        if kind == "image":
            data, changed, available = await self._normalize_send_media(data, target="image")
            if changed or available:
                options["mimetype"] = "image/jpeg"
            return await self._send_image_payload(
                jid, data, **cast(Any, options), **cast(Any, common)
            )
        if kind == "audio":
            options.pop("ptt", None)
            if ptt:
                data, changed, available = await self._normalize_send_media(
                    data, target="voice_note"
                )
                if changed or available:
                    options["mimetype"] = "audio/ogg; codecs=opus"
                if options.get("waveform") is None:
                    generated = await generate_waveform(data)
                    if generated is not None:
                        options["waveform"] = generated
                return await self._send_voice_note_payload(
                    jid, data, **cast(Any, options), **cast(Any, common)
                )
            return await self._send_audio_payload(
                jid, data, **cast(Any, options), **cast(Any, common)
            )
        if kind == "voice_note":
            data, changed, available = await self._normalize_send_media(data, target="voice_note")
            if changed or available:
                options["mimetype"] = "audio/ogg; codecs=opus"
            if options.get("waveform") is None:
                generated = await generate_waveform(data)
                if generated is not None:
                    options["waveform"] = generated
            return await self._send_voice_note_payload(
                jid, data, **cast(Any, options), **cast(Any, common)
            )
        if kind == "video":
            data, changed, available = await self._normalize_send_media(data, target="video")
            if changed or available:
                options["mimetype"] = "video/mp4"
            return await self._send_video_payload(
                jid, data, **cast(Any, options), **cast(Any, common)
            )
        if kind == "document":
            return await self._send_document_payload(
                jid, data, **cast(Any, options), **cast(Any, common)
            )
        if kind == "sticker":
            for field in ("is_animated", "is_lottie", "ai_creator"):
                if field in options and not isinstance(options[field], bool):
                    raise TypeError(f"sticker {field} must be a bool")
            for field in ("accessibility_label", "creator", "name_pack", "pack_id"):
                if field in options and not isinstance(options[field], str):
                    raise TypeError(f"sticker {field} must be a string")
            if "emojis" in options and (
                not isinstance(options["emojis"], list)
                or not all(isinstance(item, str) for item in options["emojis"])
            ):
                raise TypeError("sticker emojis must be a list of strings")
            audio_data = options.pop("audio", None)
            seconds = options.pop("seconds", None)
            waveform = options.pop("waveform", None)
            if audio_data is not None:
                if not isinstance(audio_data, (bytes, bytearray, memoryview, Path, str)):
                    raise TypeError("sticker audio must be bytes, a path, or an HTTP(S) URL")
                if seconds is not None and (
                    not isinstance(seconds, int) or isinstance(seconds, bool) or seconds <= 0
                ):
                    raise ValueError("sticker audio seconds must be a positive integer")
                if waveform is not None and (
                    not isinstance(waveform, (bytes, bytearray, memoryview))
                    or len(waveform) != 64
                    or any(level > 100 for level in waveform)
                ):
                    raise ValueError("sticker audio waveform must contain 64 levels from 0 to 100")
                audio_source = await self._load_media_input(audio_data)
                audio_source, _audio_changed, _available = await self._normalize_send_media(
                    audio_source, target="sticker_audio"
                )
                options["audio_data"] = audio_source
                if waveform is None:
                    waveform = await generate_waveform(audio_source)
                options["audio_seconds"] = seconds
                options["waveform"] = bytes(waveform) if waveform is not None else None
            elif seconds is not None or waveform is not None:
                raise ValueError("sticker seconds and waveform require an audio field")
            sticker_metadata: dict[str, object] = {
                key: options.pop(key)
                for key in ("creator", "name_pack", "emojis", "pack_id")
                if key in options
            }
            if not options.get("is_lottie", False):
                data, changed, available = await self._normalize_send_media(
                    data, target="sticker", animated=bool(options.get("is_animated", False))
                )
                if changed or available:
                    options["mimetype"] = "image/webp"
            if sticker_metadata:
                if isinstance(data, Path):
                    # shortcut: WebP metadata editing buffers the file; stream chunk rewriting if larger stickers need metadata.
                    if data.stat().st_size > 8 * 1024 * 1024:
                        raise ValueError(
                            "sticker metadata is limited to files no larger than 8 MiB"
                        )
                    data = await asyncio.to_thread(data.read_bytes)
                data = add_sticker_metadata(data, sticker_metadata)
            return await self._send_sticker_payload(
                jid, data, **cast(Any, options), **cast(Any, common)
            )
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
                await self._upsert_contact_info(jid_, status=status)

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
        from ..proto import WAProto_pb2 as proto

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

        from ..proto import WAProto_pb2 as proto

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
        data: bytes | Path,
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

        from ..proto import WAProto_pb2 as proto

        enc, up = await self._prepare_media_upload(
            jid, data, media_type="image", timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        im = msg.imageMessage
        self._set_media_upload_fields(im, enc, up)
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
        data: bytes | Path,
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

        from ..media import probe_ogg_opus_duration_s
        from ..proto import WAProto_pb2 as proto

        enc, up = await self._prepare_media_upload(
            jid, data, media_type="ptt", timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        am = msg.audioMessage
        self._set_media_upload_fields(am, enc, up)
        am.mimetype = mimetype
        am.ptt = True
        am.mediaKeyTimestamp = int(time.time())
        if view_once:
            am.viewOnce = True
        if seconds is None:
            seconds = await probe_duration(data)
            if seconds is None:
                probe_data = await self._small_media_bytes(data)
                dur = probe_ogg_opus_duration_s(probe_data) if probe_data is not None else None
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
        data: bytes | Path,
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
        from ..proto import WAProto_pb2 as proto

        enc, up = await self._prepare_media_upload(
            jid, data, media_type="audio", timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        am = msg.audioMessage
        self._set_media_upload_fields(am, enc, up)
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
        data: bytes | Path,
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

        from ..proto import WAProto_pb2 as proto

        enc, up = await self._prepare_media_upload(
            jid, data, media_type="document", timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        dm = msg.documentMessage
        self._set_media_upload_fields(dm, enc, up)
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
        data: bytes | Path,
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

        from ..media import probe_mp4_duration_s
        from ..proto import WAProto_pb2 as proto

        media_type = "gif" if gif_playback else "video"
        upload_type = media_type
        enc, up = await self._prepare_media_upload(
            jid, data, media_type=upload_type, timeout_s=upload_timeout_s
        )

        if seconds is None:
            seconds = await probe_duration(data)
            if seconds is None:
                probe_data = await self._small_media_bytes(data)
                dur = probe_mp4_duration_s(probe_data) if probe_data is not None else None
                if dur is not None:
                    seconds = max(int(dur + 0.5), 0)

        msg = proto.Message()
        vm = msg.videoMessage
        self._set_media_upload_fields(vm, enc, up)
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
        data: bytes | Path,
        *,
        mimetype: str = "image/webp",
        is_animated: bool | None = None,
        width: int | None = None,
        height: int | None = None,
        png_thumbnail: bytes | None = None,
        audio_data: bytes | Path | None = None,
        audio_seconds: int | None = None,
        waveform: bytes | None = None,
        is_lottie: bool | None = None,
        accessibility_label: str | None = None,
        ai_creator: bool | None = None,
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

        from ..media import probe_webp_size
        from ..proto import WAProto_pb2 as proto

        if width is None or height is None:
            probe_data = data if isinstance(data, bytes) else None
            if isinstance(data, Path) and data.stat().st_size <= 2 * 1024 * 1024:
                probe_data = await asyncio.to_thread(data.read_bytes)
            size = probe_webp_size(probe_data) if probe_data is not None else None
            if size:
                width = width or size[0]
                height = height or size[1]

        if jid.endswith("@newsletter") and audio_data is not None:
            raise ValueError("audio stickers are not supported in newsletters")
        enc, up = await self._prepare_media_upload(
            jid, data, media_type="sticker", timeout_s=upload_timeout_s
        )

        msg = proto.Message()
        sm = msg.stickerMessage
        self._set_media_upload_fields(sm, enc, up)
        sm.mimetype = mimetype
        sm.mediaKeyTimestamp = int(time.time())
        if width is not None:
            sm.width = int(width)
        if height is not None:
            sm.height = int(height)
        if is_animated is not None:
            sm.isAnimated = bool(is_animated)
        if is_lottie is not None:
            sm.isLottie = is_lottie
        if accessibility_label is not None:
            sm.accessibilityLabel = accessibility_label
        if ai_creator is not None:
            sm.isAiSticker = ai_creator
        if png_thumbnail is not None:
            sm.pngThumbnail = bytes(png_thumbnail)
        if audio_data is not None:
            audio_enc, audio_up = await self._prepare_media_upload(
                jid, audio_data, media_type="audio", timeout_s=upload_timeout_s
            )
            audio = sm.audioMessage
            self._set_media_upload_fields(audio, audio_enc, audio_up)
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

        from ..proto import WAProto_pb2 as proto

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

        from ..proto import WAProto_pb2 as proto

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

    @overload
    async def download_message_media(
        self,
        msg: WAProtoMessage | WAWebMessageInfo,
        *,
        validate: bool = True,
        max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
        timeout_s: float = 30.0,
        stream: Literal[False] = False,
    ) -> bytes: ...

    @overload
    async def download_message_media(
        self,
        msg: WAProtoMessage | WAWebMessageInfo,
        *,
        validate: bool = True,
        max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
        timeout_s: float = 30.0,
        stream: Literal[True],
    ) -> AsyncIterator[bytes]: ...

    async def download_message_media(
        self,
        msg: WAProtoMessage | WAWebMessageInfo,
        *,
        validate: bool = True,
        max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
        timeout_s: float = 30.0,
        stream: bool = False,
    ) -> bytes | AsyncIterator[bytes]:
        if stream:
            return self.download_message_media_stream(
                msg, validate=validate, max_bytes=max_bytes, timeout_s=timeout_s
            )
        data = bytearray()
        async for chunk in self.download_message_media_stream(
            msg, validate=validate, max_bytes=max_bytes, timeout_s=timeout_s
        ):
            data.extend(chunk)
        return bytes(data)

    async def download_message_media_stream(
        self,
        msg: WAProtoMessage | WAWebMessageInfo,
        *,
        validate: bool = True,
        max_bytes: int | None = DEFAULT_MAX_MEDIA_DOWNLOAD_BYTES,
        timeout_s: float = 30.0,
    ) -> AsyncIterator[bytes]:
        """
        Stream decrypted media chunks for an (already decrypted) proto message.

        Supports: imageMessage, audioMessage, documentMessage, videoMessage, stickerMessage.

        Accepts a WAProto ``Message`` from ``WAMessage.message`` or a
        ``WebMessageInfo`` wrapper. Encrypted data is verified before yielding.
        """

        # Import lazily; big.
        from ..proto import WAProto_pb2 as proto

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

        import hashlib

        digest = hashlib.sha256()
        try:
            async for chunk in download_and_decrypt_media_stream(
                direct_path=direct_path,
                url=url,
                media_key=media_key,
                media_type=media_type,
                validate_mac=validate,
                max_bytes=max_bytes,
                timeout_s=timeout_s,
            ):
                digest.update(chunk)
                yield chunk
        except Exception as e:
            raise MediaDownloadError(str(e)) from e

        if validate and exp_file_sha256 and digest.digest() != exp_file_sha256:
            raise MediaDownloadError("media plaintext sha256 mismatch")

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
        from ..proto import WAProto_pb2 as proto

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
        association: Mapping[str, Any] | None = None,
    ) -> str:
        from ..proto import WAProto_pb2 as proto

        if association is None:
            association = _MESSAGE_ASSOCIATION.get()
        if association is not None:
            association_type = association.get("type")
            parent = association.get("parent")
            message_index = association.get("message_index", 0)
            if not isinstance(association_type, (str, int)) or isinstance(association_type, bool):
                raise TypeError("association.type must be a protobuf enum name or integer")
            if not isinstance(parent, (WAMessage, QuotedMessage, WAMessageKey)):
                raise TypeError("association.parent must be a WAMessage, QuotedMessage, or key")
            if (
                not isinstance(message_index, int)
                or isinstance(message_index, bool)
                or message_index < 0
            ):
                raise TypeError("association.message_index must be a non-negative integer")
            key, _ = _quoted_message_parts(parent)
            enum = proto.MessageAssociation.AssociationType
            if association_type == "HD":
                if jid == STATUS_JID or jid.endswith("@broadcast"):
                    raise ValueError("HD associations are not supported for status or broadcasts")
                if msg.HasField("imageMessage"):
                    association_type = "HD_IMAGE_DUAL_UPLOAD"
                elif (
                    msg.HasField("videoMessage")
                    and not view_once
                    and not msg.videoMessage.gifPlayback
                ):
                    association_type = "HD_VIDEO_DUAL_UPLOAD"
                else:
                    raise ValueError("HD association requires a non-view-once image or video")
            if association_type == "HEVC_VIDEO_DUAL_UPLOAD" and (
                jid == STATUS_JID or jid.endswith("@broadcast")
            ):
                raise ValueError("HEVC associations are not supported for status or broadcasts")
            if association_type == "HEVC_VIDEO_DUAL_UPLOAD" and (
                not msg.HasField("videoMessage") or view_once or msg.videoMessage.gifPlayback
            ):
                raise ValueError("HEVC association requires a non-view-once, non-GIF video")
            try:
                if isinstance(association_type, str):
                    association_value = enum.Value(association_type)
                else:
                    enum.Name(association_type)
                    association_value = association_type
            except (TypeError, ValueError) as exc:
                raise ValueError(f"unknown message association type: {association_type!r}") from exc
            target = msg.messageContextInfo.messageAssociation
            target.associationType = association_value
            target.parentMessageKey.CopyFrom(_proto_message_key(proto, key))
            target.messageIndex = message_index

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
        mutation = _NEWSLETTER_MUTATION.get()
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

        mutation_mode, mutation_key = mutation if mutation else (None, None)
        if mutation_key is not None:
            if mutation_key.remote_jid != jid or not mutation_key.from_me:
                raise ValueError(
                    "newsletter edits and deletes require your own post in this channel"
                )
            if mutation_mode == "delete" and not mutation_key.server_id:
                raise ValueError("newsletter deletes require the post server_id")
            if mutation_mode == "edit" and not inner.protocolMessage.HasField("editedMessage"):
                raise ValueError("newsletter edit requires edited text content")

        msg_id = mutation_key.id if mutation_key else self.signal.new_message_id()
        tag_event = f"tag:{msg_id}"
        newsletter_media = _NEWSLETTER_MEDIA.get()
        attrs = {"id": msg_id, "to": jid, "type": stanza_type}
        plaintext_attrs: dict[str, str] = {}
        if mutation_mode:
            attrs["edit"] = "3" if mutation_mode == "edit" else "8"
            attrs["type"] = "text"
            if mutation_mode == "delete" and mutation_key is not None:
                attrs["server_id"] = mutation_key.server_id or ""
        elif stanza_type == "media":
            if newsletter_media is not None and newsletter_media[1]:
                media_type, handle = newsletter_media
                attrs["media_id"] = handle
                plaintext_attrs["mediatype"] = media_type
            elif inner.HasField("contactMessage") or inner.HasField("contactsArrayMessage"):
                plaintext_attrs["mediatype"] = "vcard"
            else:
                raise MediaUploadError("newsletter media message is missing its upload handle")
        plaintext = (
            inner.protocolMessage.editedMessage.SerializeToString()
            if mutation_mode == "edit"
            else None
            if mutation_mode == "delete"
            else msg.SerializeToString()
        )
        plaintext_node = BinaryNode(tag="plaintext", attrs=plaintext_attrs, content=plaintext)
        fut = self.socket.events.wait_for_future(tag_event) if wait_ack else None
        try:
            await self.socket.send_node(
                BinaryNode(tag="message", attrs=attrs, content=[plaintext_node])
            )
            if fut is not None:
                ack = await asyncio.wait_for(fut, timeout=timeout_s)
        finally:
            if fut is not None:
                self.socket.events._remove_waiter_future(tag_event, fut)
        if fut is not None and isinstance(ack, BinaryNode) and ack.attrs.get("class") == "message":
            error = ack.attrs.get("error")
            if error:
                raise SendRejectedError(code=str(error), ack_attrs=dict(ack.attrs))
            server_id = ack.attrs.get("server_id")
            if server_id and not mutation_mode:
                key = WAMessageKey(remote_jid=jid, id=msg_id, from_me=True, server_id=server_id)
                await self.socket.events.emit(
                    "messages.update",
                    [{"key": key, "update": {"key": key, "status": "server_ack"}}],
                )

        me = self.socket.auth.creds.me
        timestamp_s = int(time.time())
        await self._store_write(self.store.upsert_chat, ChatInfo(jid=jid))
        if mutation_mode == "delete" and mutation_key is not None:
            await self.socket.events.emit("messages.delete", {"keys": [mutation_key]})
        elif mutation_mode == "edit" and mutation_key is not None:
            await self.socket.events.emit(
                "messages.update",
                [{"key": mutation_key, "update": {"message": inner.protocolMessage.editedMessage}}],
            )
        else:
            await self._store_write(
                self.store.add_message,
                MessageInfo(
                    id=msg_id,
                    chat_jid=jid,
                    sender_jid=jid_normalized_user(me.id) if me else None,
                    timestamp_s=timestamp_s,
                    text=extract_message_text(inner),
                    from_me=True,
                    raw=msg,
                ),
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

        from ..proto import WAProto_pb2 as proto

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
                raw = (await self.socket.auth.keys.get("sender-key-memory", [dest_jid])).get(
                    dest_jid
                )
                if isinstance(raw, dict):
                    sender_key_map = {str(k): bool(v) for k, v in raw.items()}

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
            await self._store_write(self.store.upsert_chat, ChatInfo(jid=dest_jid))
            await self._store_write(
                self.store.add_message,
                MessageInfo(
                    id=msg_id,
                    chat_jid=dest_jid,
                    sender_jid=jid_normalized_user(me.id) or me.id,
                    timestamp_s=now_s,
                    text=text,
                    from_me=True,
                    raw=msg,
                ),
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
            res = await self.socket.auth.keys.get("tctoken", [j])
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
        await self._store_write(self.store.upsert_chat, ChatInfo(jid=dest_jid))
        await self._store_write(
            self.store.add_message,
            MessageInfo(
                id=msg_id,
                chat_jid=dest_jid,
                sender_jid=jid_normalized_user(me.id) or me.id,
                timestamp_s=now_s,
                text=text,
                raw=msg,
            ),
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
            with contextlib.suppress(OSError, http.client.HTTPException):
                body = e.read()
            raise MediaUploadError(f"upload http error {e.code}: {body[:200]!r}") from e
        except (
            urllib.error.URLError,
            OSError,
            TimeoutError,
            ValueError,
            http.client.HTTPException,
        ) as e:
            raise MediaUploadError(f"upload failed: {e}") from e

    def _upload_media_post_file(
        self, url: str, data: Path, *, timeout_s: float, origin: str = DEFAULT_ORIGIN
    ) -> bytes:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise MediaUploadError("media upload URL must use HTTPS")
        connection = http.client.HTTPSConnection(
            parsed.hostname, parsed.port or 443, timeout=timeout_s
        )
        target = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
        try:
            connection.putrequest("POST", target)
            connection.putheader("Host", parsed.netloc)
            connection.putheader("Origin", origin)
            connection.putheader("User-Agent", "pyleys/0.1")
            connection.putheader("Content-Type", "application/octet-stream")
            connection.putheader("Content-Length", str(data.stat().st_size))
            connection.endheaders()
            with data.open("rb") as stream:
                while chunk := stream.read(64 * 1024):
                    connection.send(chunk)
            response = connection.getresponse()
            body = response.read(1024 * 1024 + 1)
            if len(body) > 1024 * 1024:
                raise MediaUploadError("upload response exceeded 1 MiB")
            if response.status < 200 or response.status >= 300:
                raise MediaUploadError(f"upload http error {response.status}: {body[:200]!r}")
            return body
        except MediaUploadError:
            raise
        except (OSError, TimeoutError, http.client.HTTPException) as exc:
            raise MediaUploadError(f"upload failed: {exc}") from exc
        finally:
            connection.close()

    async def _upload_encrypted_media(
        self,
        *,
        media_type: str,
        enc: EncryptedMedia | EncryptedMediaFile,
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
            from ..socket import MediaHost

            hosts = [MediaHost(hostname="mmg.whatsapp.net")]

        for _attempt in range(2):
            for host in hosts:
                enc_length = (
                    enc.enc_length if isinstance(enc, EncryptedMediaFile) else len(enc.enc_bytes)
                )
                if (
                    host.max_content_length_bytes is not None
                    and enc_length > host.max_content_length_bytes
                ):
                    continue
                url = build_upload_url(
                    hostname=host.hostname,
                    auth=info.auth,
                    media_type=media_type,
                    file_enc_sha256=enc.file_enc_sha256,
                )
                try:
                    if isinstance(enc, EncryptedMediaFile):
                        body = await asyncio.to_thread(
                            self._upload_media_post_file,
                            url,
                            enc.enc_path,
                            timeout_s=timeout_s,
                        )
                    else:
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
                except (
                    MediaUploadError,
                    urllib.error.URLError,
                    OSError,
                    TimeoutError,
                    ValueError,
                    UnicodeError,
                    http.client.HTTPException,
                ) as e:
                    last_err = e
                    continue

            # Retry with refreshed media_conn once.
            info = await self.socket.refresh_media_conn(force=True)
            hosts = info.hosts or hosts

        raise MediaUploadError(str(last_err) if last_err else "media upload failed")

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
            signal_jid = self.signal.resolve_jid(jid)
            if await self.signal.validate_session(signal_jid):
                continue
            if signal_jid not in to_fetch:
                to_fetch.append(signal_jid)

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
            await self.signal.inject_outgoing_session(jid, bundle)

        missing = [jid for jid in to_fetch if not await self.signal.validate_session(jid)]
        if missing:
            raise SignalError(
                "WhatsApp did not provide usable Signal sessions for: " + ", ".join(missing)
            )

    def _parse_encrypt_iq(self, stanza: BinaryNode) -> dict[str, PreKeyBundle]:
        from ..signal.repository import PreKeyBundle, PreKeyBundleKey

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
                except (ProtobufDecodeError, ValueError, TypeError) as e:
                    await self.socket.events.emit(
                        "message.decode_error", {"jid": author_jid, "error": str(e)}
                    )
                    return

                # Import lazily; big.
                from ..proto import WAProto_pb2 as proto

                msg = proto.Message()
                try:
                    msg.ParseFromString(wa)
                except ProtobufDecodeError as e:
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
                    await self._upsert_contact_info(sender_jid, notify=notify)
                if notify and chat_jid and self._is_user_like_jid(chat_jid):
                    # Only populate chat names from `notify` if we don't have a better one yet.
                    existing = self.store.get_chat(chat_jid)
                    if existing is None or not existing.name:
                        await self._store_write(
                            self.store.upsert_chat, ChatInfo(jid=chat_jid, name=notify)
                        )
                    await self._upsert_contact_info(chat_jid, notify=notify)

                text = extract_message_text(inner)
                ts = int(stanza.attrs.get("t") or 0)
                mid = stanza.attrs.get("id") or ""

                if chat_jid:
                    me = self.socket.auth.creds.me
                    my_jid = jid_normalized_user(me.id) if me else None
                    await self._store_write(self.store.upsert_chat, ChatInfo(jid=chat_jid))
                    await self._store_write(
                        self.store.add_message,
                        MessageInfo(
                            id=mid,
                            chat_jid=chat_jid,
                            sender_jid=sender_jid,
                            timestamp_s=ts,
                            text=text,
                            from_me=sender_jid == my_jid if my_jid else None,
                            raw=inner,
                        ),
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
                        except (AttributeError, TypeError, ValueError):
                            continue

                        for aj in list(dict.fromkeys([j for j in author_candidates if j])):
                            try:
                                await self.signal.process_sender_key_distribution_message(
                                    group_id,
                                    author_jid=aj,
                                    distribution_bytes=dist_raw,
                                )
                            except (SignalError, ValueError, TypeError) as e:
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
                    self.socket.events.spawn(
                        self._handle_history_sync(notif),
                        listener="messaging-history.set",
                        value=notif,
                        name="pyleys.history_sync",
                    )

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
                    except (AppStateError, AttributeError, TypeError, ValueError) as e:
                        await self.socket.events.emit(
                            "app_state.key_share_error", {"error": str(e)}
                        )

            await _decrypt_one(bytes(child.content), typ=enc_type)
