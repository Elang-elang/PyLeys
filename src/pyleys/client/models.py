"""Client-facing configuration and operation result models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from ..socket import SocketConfig

ChatState = Literal["composing", "paused", "recording"]


@dataclass(slots=True)
class ClientConfig:
    """High-level client configuration, including its WebSocket settings."""

    socket: SocketConfig = field(default_factory=SocketConfig)


@dataclass(frozen=True, slots=True)
class MediaUpload:
    """Uploaded media URL and path returned by WhatsApp's media service."""

    media_url: str
    direct_path: str
    handle: str | None = None
    file_sha256: bytes | None = None
    file_length: int | None = None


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


def newsletter_metadata_from_payload(payload: Any) -> NewsletterMetadata | None:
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

    def field_text(value: Any) -> str | None:
        if isinstance(value, dict):
            value = value.get("text")
        return value if isinstance(value, str) else None

    picture_value = thread.get("picture") or payload.get("picture")
    picture = None
    if isinstance(picture_value, dict):
        direct_path = picture_value.get("direct_path") or picture_value.get("directPath")
        picture = NewsletterPicture(
            id=picture_value.get("id") if isinstance(picture_value.get("id"), str) else None,
            direct_path=direct_path if isinstance(direct_path, str) else None,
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
    name = field_text(thread.get("name")) or field_text(payload.get("name")) or ""
    description = field_text(thread.get("description")) or field_text(payload.get("description"))
    invite = thread.get("invite") or payload.get("invite")
    verification = thread.get("verification") or payload.get("verification")
    mute_state = viewer.get("mute") or payload.get("mute_state")
    return NewsletterMetadata(
        id=newsletter_id,
        name=name,
        description=description,
        invite=invite if isinstance(invite, str) else None,
        creation_time=creation_time,
        subscribers=subscribers,
        verification=verification if isinstance(verification, str) else None,
        mute_state=mute_state if isinstance(mute_state, str) else None,
        picture=picture,
    )
