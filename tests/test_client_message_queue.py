from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, cast

import pytest

from pyleys.auth.state import AuthenticationState
from pyleys.auth.utils import init_auth_creds
from pyleys.client import WhatsAppClient
from pyleys.wabinary.types import BinaryNode


class MemoryKeyStore:
    async def get(self, _key_type: str, ids: list[str]) -> dict[str, object]:
        return {key_id: None for key_id in ids}

    async def set(self, _data: Mapping[str, Mapping[str, Any | None]]) -> None:
        return None

    async def clear(self) -> None:
        return None


@pytest.mark.asyncio
async def test_message_stanza_queue_is_bounded_and_applies_backpressure() -> None:
    client = WhatsAppClient(
        auth=AuthenticationState(creds=init_auth_creds(), keys=MemoryKeyStore())
    )
    client._message_queue = asyncio.Queue(maxsize=1)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    processed: list[str] = []

    async def process(stanza: BinaryNode) -> None:
        if stanza.attrs["id"] == "one":
            first_started.set()
            await release_first.wait()
        processed.append(stanza.attrs["id"])

    cast(Any, client)._on_message_stanza = process
    await client._schedule_message_stanza(BinaryNode(tag="message", attrs={"id": "one"}))
    await first_started.wait()
    await client._schedule_message_stanza(BinaryNode(tag="message", attrs={"id": "two"}))

    blocked = asyncio.create_task(
        client._schedule_message_stanza(BinaryNode(tag="message", attrs={"id": "three"}))
    )
    await asyncio.sleep(0)
    assert not blocked.done()

    release_first.set()
    await asyncio.wait_for(blocked, timeout=1)
    await asyncio.wait_for(client._message_queue.join(), timeout=1)
    await client.disconnect()

    assert processed == ["one", "two", "three"]
