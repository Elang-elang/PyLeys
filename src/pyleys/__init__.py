"""Async Python client for the WhatsApp Web protocol."""

from __future__ import annotations

from .auth.backends import SingleFileAuthState, SQLiteAuthState
from .auth.state import AuthenticationState, AuthStatePersistence
from .auth.store import MultiFileAuthState
from .client import (
    ChatState,
    ClientConfig,
    MediaUpload,
    NewsletterMetadata,
    NewsletterPicture,
    WhatsAppClient,
    make_wa_client,
)
from .defaults import BrowserIdentity, Browsers
from .exceptions import MediaRetryError, PyLeysError
from .messages import MessageBuilder, MessageUpsert, QuotedMessage, WAMessage, WAMessageKey
from .socket import (
    CommunityGroup,
    CommunityGroups,
    CommunityMetadata,
    CommunityParticipant,
    ConnectionUpdate,
    GroupMetadata,
    GroupParticipant,
    MediaConnInfo,
    MediaHost,
    SocketConfig,
)
from .store import ChatInfo, ContactInfo, MessageInfo, SQLiteStore
from .types import (
    ButtonsSpec,
    CarouselSpec,
    DecryptedMessage,
    EventHandler,
    EventInviteContent,
    EventInviteSpec,
    EventName,
    EventSpec,
    ListSpec,
    MediaUpdate,
    MessageContent,
    NativeFlowSpec,
    ProductSnapshotSpec,
    ProductSpec,
    RichHtmlSpec,
    RichResponseSpec,
    SendOptions,
    StickerAudioContent,
    StickerAudioSpec,
    TemplateButtonsSpec,
)
from .wabinary import BinaryNode

# aliasing
WAClient = WhatsAppClient

__all__ = [
    "AuthStatePersistence",
    "AuthenticationState",
    "BinaryNode",
    "BrowserIdentity",
    "Browsers",
    "ButtonsSpec",
    "CarouselSpec",
    "ChatInfo",
    "ChatState",
    "ClientConfig",
    "CommunityGroup",
    "CommunityGroups",
    "CommunityMetadata",
    "CommunityParticipant",
    "ConnectionUpdate",
    "ContactInfo",
    "DecryptedMessage",
    "EventHandler",
    "EventInviteContent",
    "EventInviteSpec",
    "EventName",
    "EventSpec",
    "GroupMetadata",
    "GroupParticipant",
    "ListSpec",
    "MediaConnInfo",
    "MediaHost",
    "MediaRetryError",
    "MediaUpdate",
    "MediaUpload",
    "MessageBuilder",
    "MessageContent",
    "MessageInfo",
    "MessageUpsert",
    "MultiFileAuthState",
    "NativeFlowSpec",
    "NewsletterMetadata",
    "NewsletterPicture",
    "ProductSnapshotSpec",
    "ProductSpec",
    "PyLeysError",
    "QuotedMessage",
    "RichHtmlSpec",
    "RichResponseSpec",
    "SQLiteAuthState",
    "SQLiteStore",
    "SendOptions",
    "SingleFileAuthState",
    "SocketConfig",
    "StickerAudioContent",
    "StickerAudioSpec",
    "TemplateButtonsSpec",
    "WAClient",
    "WAMessage",
    "WAMessageKey",
    "WhatsAppClient",
    "make_wa_client",
]

__version__ = "0.1.0a1"
