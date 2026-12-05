from __future__ import annotations

import json
import secrets
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ..messages import (
    QuotedMessage,
    WAMessage,
    WAMessageKey,
)
from ..wabinary.types import BinaryNode

if TYPE_CHECKING:
    from ..proto.WAProto_pb2 import Message as WAProtoMessage
else:
    from google.protobuf.message import Message as WAProtoMessage


def _proto_message_key(proto: Any, key: WAMessageKey) -> Any:
    values = {"remoteJid": key.remote_jid, "id": key.id, "fromMe": key.from_me}
    if key.participant:
        values["participant"] = key.participant
    return proto.MessageKey(**values)


def _quoted_message_parts(
    quoted: WAMessage | QuotedMessage | WAMessageKey,
) -> tuple[WAMessageKey, WAProtoMessage | None]:
    if isinstance(quoted, (WAMessage, QuotedMessage)):
        return quoted.key, quoted.message
    if isinstance(quoted, WAMessageKey):
        return quoted, None
    raise TypeError("quoted must be a WAMessage, QuotedMessage, or WAMessageKey")


def _content_context_info(msg: Any) -> Any | None:
    if msg.HasField("conversation"):
        msg.extendedTextMessage.text = msg.conversation
        msg.ClearField("conversation")
    descriptor = getattr(msg, "DESCRIPTOR", None)
    if descriptor is None:
        return None
    for descriptor_field in descriptor.fields:
        if descriptor_field.message_type is None or descriptor_field.name in (
            "contextInfo",
            "messageContextInfo",
        ):
            continue
        try:
            if not msg.HasField(descriptor_field.name):
                continue
        except ValueError:
            continue
        inner = getattr(msg, descriptor_field.name)
        inner_descriptor = getattr(inner, "DESCRIPTOR", None)
        if inner_descriptor is not None and "contextInfo" in inner_descriptor.fields_by_name:
            return inner.contextInfo
    return None


def _populate_proto_message(target: Any, values: Mapping[str, Any]) -> None:
    """Copy a Pythonic mapping into a generated WAProto message, rejecting unknown fields."""
    fields = target.DESCRIPTOR.fields_by_name
    for name, value in values.items():
        field_name = "".join(
            part.capitalize() if i else part for i, part in enumerate(name.split("_"))
        )
        field_name = field_name[:1].lower() + field_name[1:]
        field = fields.get(field_name)
        if field is None:
            raise TypeError(f"unknown {target.DESCRIPTOR.name} field: {name}")
        if field.is_repeated:
            if not isinstance(value, (list, tuple)):
                raise TypeError(f"{name} must be a list")
            repeated = getattr(target, field_name)
            if field.message_type:
                for item in value:
                    if not isinstance(item, Mapping):
                        raise TypeError(f"{name} items must be mappings")
                    _populate_proto_message(repeated.add(), item)
            else:
                repeated.extend(value)
        elif field.message_type:
            if not isinstance(value, Mapping):
                raise TypeError(f"{name} must be a mapping")
            _populate_proto_message(getattr(target, field_name), value)
        elif field.enum_type and isinstance(value, str):
            enum_value = field.enum_type.values_by_name.get(value.upper())
            if enum_value is None:
                raise ValueError(f"unknown {field.enum_type.name} value for {name}: {value}")
            setattr(target, field_name, enum_value.number)
        else:
            setattr(target, field_name, value)


def _native_flow_button(button: Mapping[str, Any]) -> tuple[str, str]:
    """Return the WhatsApp native-flow name and its JSON parameter string."""
    name = button.get("name", button.get("type"))
    aliases = {"reply": "quick_reply", "url": "cta_url", "copy": "cta_copy", "call": "cta_call"}
    name = aliases.get(name, name)
    if not isinstance(name, str) or not name:
        raise TypeError("native-flow button requires a name")
    params = button.get("params")
    if params is None:
        params = {
            {"text": "display_text", "label": "display_text"}.get(key, key): value
            for key, value in button.items()
            if key not in {"name", "type", "params"}
        }
    if not isinstance(params, Mapping):
        raise TypeError("native-flow button params must be a mapping")
    return name, json.dumps(dict(params), ensure_ascii=False, separators=(",", ":"))


def _native_flow_biz_node() -> BinaryNode:
    return BinaryNode(
        tag="biz",
        attrs={
            "actual_actors": "2",
            "host_storage": "2",
            "privacy_mode_ts": str(int(time.time())),
        },
        content=[
            BinaryNode(
                tag="interactive",
                attrs={"type": "native_flow", "v": "1"},
                content=[BinaryNode(tag="native_flow", attrs={"v": "9", "name": "mixed"})],
            )
        ],
    )


def _list_biz_node() -> BinaryNode:
    return BinaryNode(
        tag="biz",
        attrs={
            "actual_actors": "2",
            "host_storage": "2",
            "privacy_mode_ts": str(int(time.time())),
        },
        content=[
            BinaryNode(tag="list", attrs={"v": "2", "type": "product_list"}),
            BinaryNode(
                tag="quality_control",
                attrs={"decision_id": secrets.token_hex(20), "source_type": "third_party"},
                content=[BinaryNode(tag="decision_source", attrs={"value": "df"})],
            ),
        ],
    )


def _node_child(node: BinaryNode | None, tag: str) -> BinaryNode | None:
    if node is None or not isinstance(node.content, list):
        return None
    return next(
        (child for child in node.content if isinstance(child, BinaryNode) and child.tag == tag),
        None,
    )


def _node_children(node: BinaryNode | None, tag: str) -> list[BinaryNode]:
    if node is None or not isinstance(node.content, list):
        return []
    return [child for child in node.content if isinstance(child, BinaryNode) and child.tag == tag]
