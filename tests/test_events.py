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
    assert await events.flush() is True
    await asyncio.wait_for(done.wait(), timeout=1)

    assert len(processed) == 1
    assert len(received) == 1
    assert received[0].type == "notify"
    assert received[0].messages == []


@pytest.mark.asyncio
async def test_public_listener_failure_emits_hierarchical_error_payload() -> None:
    events = AsyncEventEmitter()
    value = MessageUpsert(messages=[], type="notify")
    reported = {}
    expected_names = ["error", "error.messages", "error.messages.upsert"]
    for event_name in expected_names:
        events.on_public(
            event_name, lambda failure, name=event_name: reported.setdefault(name, failure)
        )

    def broken(_value) -> None:
        raise ValueError("bad listener")

    events.on_public("messages.upsert", broken)
    await events.emit("messages.upsert", value)
    await asyncio.wait_for(events._queue.join(), timeout=1)

    assert list(reported) == expected_names
    failure = reported["error"]
    assert failure.listener == "messages.upsert"
    assert failure.value is value
    assert isinstance(failure.error, ValueError)
    assert all(payload is failure for payload in reported.values())


@pytest.mark.asyncio
async def test_internal_listener_failure_reports_error_then_reraises() -> None:
    events = AsyncEventEmitter()
    value = {"id": "connection-1"}
    reported = []
    events.on_public("error.connection.update", reported.append)

    async def broken(_value) -> None:
        raise RuntimeError("protocol handler failed")

    events.on_internal("connection.update", broken)
    with pytest.raises(RuntimeError, match="protocol handler failed"):
        await events.emit("connection.update", value)

    assert len(reported) == 1
    assert reported[0].listener == "connection.update"
    assert reported[0].value is value
    assert isinstance(reported[0].error, RuntimeError)


@pytest.mark.asyncio
async def test_processor_failure_is_reported_on_error_process() -> None:
    events = AsyncEventEmitter()
    reported = []
    events.on_public("error.process", reported.append)

    def broken(_batch) -> None:
        raise ValueError("bad processor")

    events.process(broken)
    events.on_public("messages.upsert", lambda _value: None)
    events.buffer()
    await events.emit("messages.upsert", MessageUpsert(messages=[], type="notify"))
    await events.flush()
    await asyncio.wait_for(events._queue.join(), timeout=1)

    assert len(reported) == 1
    assert reported[0].listener == "process"
    assert reported[0].value == {"messages.upsert": MessageUpsert(messages=[], type="notify")}
    assert isinstance(reported[0].error, ValueError)


@pytest.mark.asyncio
async def test_background_task_failure_is_reported_and_consumed() -> None:
    events = AsyncEventEmitter()
    reported = []
    events.on_public("error.messages.upsert", reported.append)

    async def fail() -> None:
        raise ValueError("background failed")

    task = events.spawn(
        fail(), listener="messages.upsert", value={"id": "m1"}, name="test-background"
    )
    await task
    await events.close()

    assert len(reported) == 1
    assert reported[0].listener == "messages.upsert"
    assert reported[0].value == {"id": "m1"}
    assert isinstance(reported[0].error, ValueError)


@pytest.mark.asyncio
async def test_close_drains_pending_events_and_emitter_can_restart() -> None:
    events = AsyncEventEmitter()
    received: list[str] = []
    events.on_public("message", received.append)

    await events.emit("message", "before-close")
    await events.close()
    assert received == ["before-close"]

    await events.emit("message", "after-close")
    await events.close()
    assert received == ["before-close", "after-close"]


@pytest.mark.asyncio
async def test_emit_applies_backpressure_when_public_queue_is_full() -> None:
    events = AsyncEventEmitter()
    events._queue = asyncio.Queue(maxsize=1)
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
    blocked_emit = asyncio.create_task(events.emit("message", "third"))
    await asyncio.sleep(0)
    assert not blocked_emit.done()

    release_first.set()
    await asyncio.wait_for(blocked_emit, timeout=1)
    await events.close()
    assert received == ["first", "second", "third"]


@pytest.mark.asyncio
async def test_close_from_listener_does_not_deadlock() -> None:
    events = AsyncEventEmitter()
    received: list[str] = []

    async def listener(value: str) -> None:
        received.append(value)
        if value == "stop":
            await events.close()

    events.on_public("message", listener)
    await events.emit("message", "stop")
    await asyncio.wait_for(events._queue.join(), timeout=1)
    await events.close()
    assert received == ["stop"]
