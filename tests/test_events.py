from __future__ import annotations

import asyncio

import pytest

from pyleys.messages import MessageUpsert
from pyleys.utils.events import AsyncEventEmitter


@pytest.mark.asyncio
async def test_public_async_listeners_are_fifo_and_do_not_block_emit() -> None:
    events = AsyncEventEmitter()
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    received: list[str] = []

    async def listener(value: str) -> None:
        if value == "first":
            first_started.set()
            await release_first.wait()
        received.append(value)

    events.on_public("message", listener)
    await events.emit("message", "first")
    await first_started.wait()
    await events.emit("message", "second")
    assert received == []

    release_first.set()
    await asyncio.wait_for(events._queue.join(), timeout=1)
    assert received == ["first", "second"]


@pytest.mark.asyncio
async def test_internal_listeners_remain_awaited() -> None:
    events = AsyncEventEmitter()
    completed: list[str] = []

    async def listener(value: str) -> None:
        await asyncio.sleep(0)
        completed.append(value)

    events.on_internal("internal", listener)
    await events.emit("internal", "done")
    assert completed == ["done"]

    events.on_public("internal", lambda _value: None)
    events.remove_public_listeners("internal")
    await events.emit("internal", "still-installed")
    assert completed == ["done", "still-installed"]


@pytest.mark.asyncio
async def test_once_wait_for_off_and_remove_all_listeners() -> None:
    events = AsyncEventEmitter()
    seen: list[str] = []
    events.once("ready", seen.append)
    result = asyncio.create_task(events.wait_for("ready", timeout_s=1))
    await asyncio.sleep(0)

    await events.emit("ready", "one")
    await events.emit("ready", "two")

    assert await result == "one"
    assert seen == ["one"]
    events.remove_all_listeners("ready")
    assert not events._listeners.get("ready")


@pytest.mark.asyncio
async def test_buffer_consolidates_message_upserts_and_calls_processor() -> None:
    events = AsyncEventEmitter()
    processed: list[dict[str, object]] = []
    received: list[MessageUpsert] = []
    done = asyncio.Event()

    def process(batch: dict[str, object]) -> None:
        processed.append(batch)

    def listen(upsert: MessageUpsert) -> None:
        received.append(upsert)
        done.set()

    events.process(process)
    events.on_public("messages.upsert", listen)
    events.buffer()
    await events.emit("messages.upsert", MessageUpsert(messages=[], type="notify"))
    await events.emit("messages.upsert", MessageUpsert(messages=[], type="notify"))
    assert events.flush() is True
    await asyncio.wait_for(done.wait(), timeout=1)

    assert len(processed) == 1
    assert len(received) == 1
    assert received[0].type == "notify"
    assert received[0].messages == []
