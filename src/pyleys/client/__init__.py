"""Baileys-inspired async WhatsApp client facade."""

from __future__ import annotations

from .account import _AccountMixin
from .business import _BusinessMixin
from .core import _ClientCore
from .factory import make_wa_client
from .groups import _GroupMixin
from .messages import _MessageMixin
from .models import ChatState, ClientConfig, MediaUpload, NewsletterMetadata, NewsletterPicture
from .sync import _SyncMixin


class WhatsAppClient(
    _ClientCore,
    _MessageMixin,
    _GroupMixin,
    _AccountMixin,
    _BusinessMixin,
    _SyncMixin,
):
    """High-level async client facade."""


WAClient = WhatsAppClient


__all__ = [
    "ChatState",
    "ClientConfig",
    "MediaUpload",
    "NewsletterMetadata",
    "NewsletterPicture",
    "WAClient",
    "WhatsAppClient",
    "make_wa_client",
]
