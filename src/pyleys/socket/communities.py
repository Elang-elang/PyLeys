from __future__ import annotations

from dataclasses import dataclass, field

from ..wabinary.jid import jid_encode
from ..wabinary.types import BinaryNode


@dataclass(frozen=True, slots=True)
class CommunityParticipant:
    id: str
    admin: str | None = None


@dataclass(frozen=True, slots=True)
class CommunityMetadata:
    id: str
    subject: str
    description: str | None = None
    description_id: str | None = None
    linked_parent: str | None = None
    general_chat_jid: str | None = None
    is_community: bool = False
    is_announcement: bool = False
    participants: list[CommunityParticipant] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class CommunityGroup:
    id: str
    subject: str
    creation: int | None = None
    owner: str | None = None
    size: int | None = None


@dataclass(frozen=True, slots=True)
class CommunityGroups:
    community_jid: str
    is_community: bool
    linked_groups: list[CommunityGroup]


def extract_community_metadata(response: BinaryNode) -> CommunityMetadata:
    community = _child(response, "community") or _child(response, "group")
    if community is None:
        raise ValueError("community response is missing <community/>")

    community_id = community.attrs.get("id")
    if not community_id:
        raise ValueError("community response is missing its id")
    if "@" not in community_id:
        community_id = jid_encode(community_id, "g.us")

    description_node = _child(community, "description")
    body_node = _child(description_node, "body") if description_node else None
    body = body_node.content if body_node else None
    if isinstance(body, (bytes, bytearray, memoryview)):
        description = bytes(body).decode("utf-8", errors="replace")
    elif isinstance(body, str):
        description = body
    else:
        description = None

    parent = _child(community, "parent")
    default_chat = _child(community, "default_sub_community")
    participants = [
        CommunityParticipant(id=node.attrs["jid"], admin=node.attrs.get("type"))
        for node in _children(community, "participant")
        if node.attrs.get("jid")
    ]
    return CommunityMetadata(
        id=community_id,
        subject=community.attrs.get("subject", ""),
        description=description,
        description_id=description_node.attrs.get("id") if description_node else None,
        linked_parent=(
            _child(community, "linked_parent").attrs.get("jid")
            if _child(community, "linked_parent")
            else None
        ),
        general_chat_jid=default_chat.attrs.get("jid") if default_chat else None,
        is_community=parent is not None,
        is_announcement=_child(community, "default_sub_community") is not None,
        participants=participants,
    )


def extract_community_groups(
    response: BinaryNode, community_jid: str, is_community: bool
) -> CommunityGroups:
    groups_node = _child(response, "sub_groups")
    groups = [
        CommunityGroup(
            id=jid_encode(node.attrs["id"], "g.us")
            if "@" not in node.attrs["id"]
            else node.attrs["id"],
            subject=node.attrs.get("subject", ""),
            creation=int(node.attrs["creation"]) if node.attrs.get("creation") else None,
            owner=node.attrs.get("creator"),
            size=int(node.attrs["size"]) if node.attrs.get("size") else None,
        )
        for node in _children(groups_node, "group")
        if node.attrs.get("id")
    ]
    return CommunityGroups(community_jid, is_community, groups)


def _child(node: BinaryNode | None, tag: str) -> BinaryNode | None:
    if node and isinstance(node.content, list):
        return next((child for child in node.content if child.tag == tag), None)
    return None


def _children(node: BinaryNode | None, tag: str) -> list[BinaryNode]:
    if not node or not isinstance(node.content, list):
        return []
    return [child for child in node.content if child.tag == tag]
