"""Socket primitives, configuration, and group/community helpers."""

from __future__ import annotations

from .communities import (
    CommunityGroup,
    CommunityGroups,
    CommunityMetadata,
    CommunityParticipant,
    extract_community_groups,
    extract_community_metadata,
)
from .config import SocketConfig
from .socket import (
    ConnectionUpdate,
    GroupMetadata,
    GroupParticipant,
    MediaConnInfo,
    MediaHost,
    WASocket,
)

__all__ = [
    "CommunityGroup",
    "CommunityGroups",
    "CommunityMetadata",
    "CommunityParticipant",
    "ConnectionUpdate",
    "GroupMetadata",
    "GroupParticipant",
    "MediaConnInfo",
    "MediaHost",
    "SocketConfig",
    "WASocket",
    "extract_community_groups",
    "extract_community_metadata",
]
