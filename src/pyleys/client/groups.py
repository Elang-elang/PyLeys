from __future__ import annotations

import secrets
from typing import Any, Literal

from ..socket import (
    CommunityGroups,
    CommunityMetadata,
    extract_community_groups,
    extract_community_metadata,
)
from ..store import ChatInfo
from ..wabinary.types import BinaryNode
from ._context import _ClientContext
from ._shared import _node_child, _node_children


class _GroupMixin(_ClientContext):
    """Groups methods for the public client facade."""

    async def resolve_group_name(self, jid: str) -> str | None:
        """Fetch one group's metadata and cache its WhatsApp subject locally."""

        if not jid.endswith("@g.us"):
            raise ValueError("group name resolution requires a @g.us JID")

        metadata = await self.socket.group_metadata(jid)
        await self._store_write(self.store.upsert_chat, ChatInfo(jid=jid, name=metadata.subject))
        if metadata.id != jid:
            await self._store_write(
                self.store.upsert_chat, ChatInfo(jid=metadata.id, name=metadata.subject)
            )
        return metadata.subject

    async def _group_query(
        self, jid: str, action: Literal["get", "set"], content: list[BinaryNode]
    ) -> BinaryNode:
        return await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": jid, "type": action, "xmlns": "w:g2"},
                content=content,
            )
        )

    async def create_group(self, subject: str, participants: list[str]) -> BinaryNode:
        """Create a group and return WhatsApp's group response node."""
        if not subject or not participants:
            raise ValueError("subject and at least one participant are required")
        return await self._group_query(
            "@g.us",
            "set",
            [
                BinaryNode(
                    tag="create",
                    attrs={"subject": subject, "key": secrets.token_hex(8)},
                    content=[
                        BinaryNode(tag="participant", attrs={"jid": jid}) for jid in participants
                    ],
                )
            ],
        )

    async def leave_group(self, jid: str) -> None:
        """Leave the group identified by its ``@g.us`` JID."""
        await self._group_query(
            "@g.us",
            "set",
            [
                BinaryNode(
                    tag="leave", attrs={}, content=[BinaryNode(tag="group", attrs={"id": jid})]
                )
            ],
        )

    async def update_group_subject(self, jid: str, subject: str) -> None:
        """Set the subject/title of a group."""
        await self._group_query(
            jid, "set", [BinaryNode(tag="subject", attrs={}, content=subject.encode("utf-8"))]
        )
        await self.socket.events.emit("groups.update", [{"id": jid, "subject": subject}])

    async def update_group_description(self, jid: str, description: str | None) -> None:
        """Set or remove a group's description."""
        metadata = await self.socket.group_metadata(jid)
        attrs = {"id": secrets.token_hex(6)} if description is not None else {"delete": "true"}
        if metadata.description_id:
            attrs["prev"] = metadata.description_id
        content = (
            [BinaryNode(tag="body", attrs={}, content=description.encode("utf-8"))]
            if description is not None
            else None
        )
        await self._group_query(
            jid, "set", [BinaryNode(tag="description", attrs=attrs, content=content)]
        )
        await self.socket.events.emit("groups.update", [{"id": jid, "desc": description}])

    async def update_group_setting(
        self, jid: str, setting: Literal["announcement", "not_announcement", "locked", "unlocked"]
    ) -> None:
        """Change who can send messages or edit group information."""
        if setting not in {"announcement", "not_announcement", "locked", "unlocked"}:
            raise ValueError("unsupported group setting")
        await self._group_query(jid, "set", [BinaryNode(tag=setting, attrs={})])
        field, value = (
            ("announce", True)
            if setting == "announcement"
            else ("announce", False)
            if setting == "not_announcement"
            else ("restrict", True)
            if setting == "locked"
            else ("restrict", False)
        )
        await self.socket.events.emit("groups.update", [{"id": jid, field: value}])

    async def update_group_member_add_mode(
        self, jid: str, mode: Literal["admin_add", "all_member_add"]
    ) -> None:
        """Set whether admins or all members can add participants."""
        if mode not in {"admin_add", "all_member_add"}:
            raise ValueError("unsupported member add mode")
        await self._group_query(
            jid, "set", [BinaryNode(tag="member_add_mode", attrs={}, content=mode)]
        )
        await self.socket.events.emit("groups.update", [{"id": jid, "member_add_mode": mode}])

    async def update_group_join_approval_mode(self, jid: str, enabled: bool) -> None:
        """Require admin approval for new participants joining via invite."""
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a bool")
        await self._group_query(
            jid,
            "set",
            [
                BinaryNode(
                    tag="membership_approval_mode",
                    attrs={},
                    content=[
                        BinaryNode(tag="group_join", attrs={"state": "on" if enabled else "off"})
                    ],
                )
            ],
        )
        await self.socket.events.emit("groups.update", [{"id": jid, "join_approval_mode": enabled}])

    async def update_group_participants(
        self,
        jid: str,
        participants: list[str],
        action: Literal["add", "remove", "promote", "demote"],
    ) -> BinaryNode:
        """Apply a participant action and return WhatsApp's protocol response node."""
        if action not in {"add", "remove", "promote", "demote"}:
            raise ValueError("unsupported participant action")
        result = await self._group_query(
            jid,
            "set",
            [
                BinaryNode(
                    tag=action,
                    attrs={},
                    content=[BinaryNode(tag="participant", attrs={"jid": p}) for p in participants],
                )
            ],
        )
        me = self.socket.auth.creds.me
        await self.socket.events.emit(
            "group-participants.update",
            {
                "id": jid,
                "author": me.id if me else "",
                "participants": [{"id": participant} for participant in participants],
                "action": action,
            },
        )
        return result

    async def group_join_requests(self, jid: str) -> list[dict[str, str]]:
        """Return pending requests to join a group that requires admin approval."""
        response = await self._group_query(
            jid, "get", [BinaryNode(tag="membership_approval_requests", attrs={})]
        )
        node = _node_child(response, "membership_approval_requests")
        return [dict(item.attrs) for item in _node_children(node, "membership_approval_request")]

    async def update_group_join_requests(
        self, jid: str, participants: list[str], action: Literal["approve", "reject"]
    ) -> list[dict[str, str]]:
        """Approve or reject pending group join requests and return per-participant results."""
        if action not in {"approve", "reject"}:
            raise ValueError("action must be 'approve' or 'reject'")
        response = await self._group_query(
            jid,
            "set",
            [
                BinaryNode(
                    tag="membership_requests_action",
                    attrs={},
                    content=[
                        BinaryNode(
                            tag=action,
                            attrs={},
                            content=[
                                BinaryNode(tag="participant", attrs={"jid": item})
                                for item in participants
                            ],
                        )
                    ],
                )
            ],
        )
        request_node = _node_child(response, "membership_requests_action")
        action_node = _node_child(request_node, action)
        results = [dict(item.attrs) for item in _node_children(action_node, "participant")]
        me = self.socket.auth.creds.me
        for item in results:
            participant = item.get("jid")
            if participant:
                await self.socket.events.emit(
                    "group.join-request",
                    {
                        "id": jid,
                        "author": me.id if me else "",
                        "participant": participant,
                        "action": action,
                        "method": "invite_link",
                    },
                )
        return results

    async def fetch_all_groups(self) -> dict[str, Any]:
        """Fetch participating group metadata, keyed by group JID."""
        response = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": "@g.us", "xmlns": "w:g2", "type": "get"},
                content=[
                    BinaryNode(
                        tag="participating",
                        attrs={},
                        content=[
                            BinaryNode(tag="participants", attrs={}),
                            BinaryNode(tag="description", attrs={}),
                        ],
                    )
                ],
            )
        )
        groups = _node_child(response, "groups")
        result: dict[str, Any] = {}
        for group in _node_children(groups, "group"):
            group_id = group.attrs.get("id")
            if not group_id:
                continue
            if "@" not in group_id:
                from ..wabinary.jid import jid_encode

                group_id = jid_encode(group_id, "g.us")
            result[group_id] = await self.socket.group_metadata(group_id)
        return result

    async def group_invite_code(self, jid: str) -> str | None:
        """Fetch the current invite code, or ``None`` if no code is returned."""
        result = await self._group_query(jid, "get", [BinaryNode(tag="invite", attrs={})])
        invite = next(
            (n for n in result.content or [] if isinstance(n, BinaryNode) and n.tag == "invite"),
            None,
        )
        return invite.attrs.get("code") if invite else None

    async def revoke_group_invite(self, jid: str) -> str | None:
        """Rotate a group's invite code and return its new code if provided."""
        result = await self._group_query(jid, "set", [BinaryNode(tag="invite", attrs={})])
        invite = next(
            (n for n in result.content or [] if isinstance(n, BinaryNode) and n.tag == "invite"),
            None,
        )
        return invite.attrs.get("code") if invite else None

    async def accept_group_invite(self, code: str) -> str | None:
        """Join a group using an invite code and return its JID when provided."""
        result = await self._group_query(
            "@g.us", "set", [BinaryNode(tag="invite", attrs={"code": code})]
        )
        group = next(
            (n for n in result.content or [] if isinstance(n, BinaryNode) and n.tag == "group"),
            None,
        )
        return group.attrs.get("jid") if group else None

    async def community_metadata(self, jid: str) -> CommunityMetadata:
        """Fetch community metadata, including its linked parent/general chat."""
        response = await self._group_query(
            jid, "get", [BinaryNode(tag="query", attrs={"request": "interactive"})]
        )
        return extract_community_metadata(response)

    async def fetch_all_communities(self) -> dict[str, CommunityMetadata]:
        """Fetch participating communities, keyed by community JID."""
        response = await self.socket.query(
            BinaryNode(
                tag="iq",
                attrs={"to": "@g.us", "xmlns": "w:g2", "type": "get"},
                content=[
                    BinaryNode(
                        tag="participating",
                        attrs={},
                        content=[
                            BinaryNode(tag="participants", attrs={}),
                            BinaryNode(tag="description", attrs={}),
                        ],
                    )
                ],
            )
        )
        communities = _node_child(response, "communities")
        result: dict[str, CommunityMetadata] = {}
        for community in _node_children(communities, "community"):
            metadata = extract_community_metadata(
                BinaryNode(tag="result", attrs={}, content=[community])
            )
            result[metadata.id] = metadata
        return result

    async def create_community(self, subject: str, description: str = "") -> CommunityMetadata:
        """Create a community with its general chat and return parsed metadata."""
        content = [
            BinaryNode(
                tag="description",
                attrs={"id": secrets.token_hex(6)},
                content=[BinaryNode(tag="body", attrs={}, content=description.encode("utf-8"))],
            ),
            BinaryNode(
                tag="parent", attrs={"default_membership_approval_mode": "request_required"}
            ),
            BinaryNode(tag="allow_non_admin_sub_group_creation", attrs={}),
            BinaryNode(tag="create_general_chat", attrs={}),
        ]
        response = await self._group_query(
            "@g.us", "set", [BinaryNode(tag="create", attrs={"subject": subject}, content=content)]
        )
        return extract_community_metadata(response)

    async def create_community_group(
        self, subject: str, participants: list[str], community_jid: str
    ) -> CommunityMetadata:
        """Create a subgroup linked to a community and return its metadata."""
        content = [BinaryNode(tag="participant", attrs={"jid": jid}) for jid in participants]
        content.append(BinaryNode(tag="linked_parent", attrs={"jid": community_jid}))
        response = await self._group_query(
            "@g.us",
            "set",
            [
                BinaryNode(
                    tag="create",
                    attrs={"subject": subject, "key": secrets.token_hex(8)},
                    content=content,
                )
            ],
        )
        return extract_community_metadata(response)

    async def leave_community(self, jid: str) -> None:
        await self._group_query(
            "@g.us",
            "set",
            [
                BinaryNode(
                    tag="leave", attrs={}, content=[BinaryNode(tag="community", attrs={"id": jid})]
                )
            ],
        )

    async def update_community_subject(self, jid: str, subject: str) -> None:
        await self._group_query(
            jid, "set", [BinaryNode(tag="subject", attrs={}, content=subject.encode("utf-8"))]
        )

    async def update_community_description(self, jid: str, description: str | None) -> None:
        metadata = await self.community_metadata(jid)
        attrs = {"id": secrets.token_hex(6)} if description is not None else {"delete": "true"}
        if metadata.description_id:
            attrs["prev"] = metadata.description_id
        content = (
            [BinaryNode(tag="body", attrs={}, content=description.encode("utf-8"))]
            if description is not None
            else None
        )
        await self._group_query(
            jid, "set", [BinaryNode(tag="description", attrs=attrs, content=content)]
        )

    async def link_community_group(self, group_jid: str, community_jid: str) -> None:
        await self._group_query(
            community_jid,
            "set",
            [
                BinaryNode(
                    tag="links",
                    attrs={},
                    content=[
                        BinaryNode(
                            tag="link",
                            attrs={"link_type": "sub_group"},
                            content=[BinaryNode(tag="group", attrs={"jid": group_jid})],
                        )
                    ],
                )
            ],
        )

    async def unlink_community_group(self, group_jid: str, community_jid: str) -> None:
        await self._group_query(
            community_jid,
            "set",
            [
                BinaryNode(
                    tag="unlink",
                    attrs={"unlink_type": "sub_group"},
                    content=[BinaryNode(tag="group", attrs={"jid": group_jid})],
                )
            ],
        )

    async def fetch_community_groups(self, jid: str) -> CommunityGroups:
        metadata = await self.community_metadata(jid)
        community_jid = metadata.linked_parent or metadata.id
        response = await self._group_query(
            community_jid, "get", [BinaryNode(tag="sub_groups", attrs={})]
        )
        return extract_community_groups(response, community_jid, metadata.linked_parent is None)

    async def update_community_participants(
        self,
        jid: str,
        participants: list[str],
        action: Literal["add", "remove", "promote", "demote"],
    ) -> list[dict[str, str | BinaryNode | None]]:
        """Add, remove, promote, or demote members; server permissions apply."""
        if action not in {"add", "remove", "promote", "demote"}:
            raise ValueError("unsupported participant action")
        attrs = {"linked_groups": "true"} if action == "remove" else {}
        response = await self._group_query(
            jid,
            "set",
            [
                BinaryNode(
                    tag=action,
                    attrs=attrs,
                    content=[
                        BinaryNode(tag="participant", attrs={"jid": item}) for item in participants
                    ],
                )
            ],
        )
        result = next(
            (
                node
                for node in response.content or []
                if isinstance(node, BinaryNode) and node.tag == action
            ),
            None,
        )
        if not result or not isinstance(result.content, list):
            return []
        return [
            {
                "jid": node.attrs.get("jid"),
                "status": node.attrs.get("error", "200"),
                "content": node,
            }
            for node in result.content
            if isinstance(node, BinaryNode) and node.tag == "participant"
        ]

    async def community_invite_code(self, jid: str) -> str | None:
        response = await self._group_query(jid, "get", [BinaryNode(tag="invite", attrs={})])
        invite = next(
            (
                node
                for node in response.content or []
                if isinstance(node, BinaryNode) and node.tag == "invite"
            ),
            None,
        )
        return invite.attrs.get("code") if invite else None

    async def revoke_community_invite(self, jid: str) -> str | None:
        response = await self._group_query(jid, "set", [BinaryNode(tag="invite", attrs={})])
        invite = next(
            (
                node
                for node in response.content or []
                if isinstance(node, BinaryNode) and node.tag == "invite"
            ),
            None,
        )
        return invite.attrs.get("code") if invite else None

    async def accept_community_invite(self, code: str) -> str | None:
        response = await self._group_query(
            "@g.us", "set", [BinaryNode(tag="invite", attrs={"code": code})]
        )
        community = next(
            (
                node
                for node in response.content or []
                if isinstance(node, BinaryNode) and node.tag == "community"
            ),
            None,
        )
        return community.attrs.get("jid") if community else None
