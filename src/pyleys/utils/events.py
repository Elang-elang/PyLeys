from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections import defaultdict
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from typing import Any, ParamSpec, TypeVar

from ..types import EventError

Listener = Callable[..., Awaitable[None] | None]
EventBatch = dict[str, Any]
P = ParamSpec("P")
R = TypeVar("R")
_MAX_EVENT_QUEUE_SIZE = 256


class _Stop:
    pass


_STOP = _Stop()

_BUFFERABLE_EVENTS = {
    "messaging-history.set",
    "chats.upsert",
    "chats.update",
    "chats.delete",
    "contacts.upsert",
    "contacts.update",
    "messages.upsert",
    "messages.update",
    "messages.delete",
    "messages.reaction",
    "message-receipt.update",
    "groups.update",
}


class AsyncEventEmitter:
    """Baileys-style event facade with FIFO delivery for application listeners."""

    def __init__(self) -> None:
        self._listeners: dict[str, list[Listener]] = defaultdict(list)
        self._internal_listeners: dict[str, list[Listener]] = defaultdict(list)
        self._waiters: dict[str, list[tuple[Callable[..., bool] | None, asyncio.Future[Any]]]] = (
            defaultdict(list)
        )
        self._queue: asyncio.Queue[
            tuple[str, tuple[Any, ...], dict[str, Any]] | EventBatch | _Stop
        ] = asyncio.Queue(maxsize=_MAX_EVENT_QUEUE_SIZE)
        self._dispatch_task: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._closing = False
        self._processors: list[Callable[[EventBatch], Awaitable[None] | None]] = []
        self._buffer_depth = 0
        self._buffered: dict[str, list[Any]] = defaultdict(list)

    def wait_for_future(
        self, event: str, *, predicate: Callable[..., bool] | None = None
    ) -> asyncio.Future[Any]:
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._waiters[event].append((predicate, fut))
        return fut

    def _remove_waiter_future(self, event: str, fut: asyncio.Future[Any]) -> None:
        waiters = self._waiters.get(event)
        if not waiters:
            return
        self._waiters[event] = [(p, f) for p, f in waiters if f is not fut and not f.done()]
        if not self._waiters[event]:
            self._waiters.pop(event, None)

    def on(self, event: str, listener: Listener) -> None:
        """Register an internal, awaited protocol listener."""
        self._internal_listeners[event].append(listener)

    def on_public(self, event: str, listener: Listener) -> None:
        """Register an application listener; callback delivery is FIFO and nonblocking."""
        self._listeners[event].append(listener)

    def on_internal(self, event: str, listener: Listener) -> None:
        """Register a protocol handler that must complete before stanza dispatch advances."""
        self.on(event, listener)

    def once(self, event: str, listener: Listener) -> None:
        self._once(event, listener, public=False)

    def once_public(self, event: str, listener: Listener) -> None:
        self._once(event, listener, public=True)

    def _once(self, event: str, listener: Listener, *, public: bool) -> None:
        async def one_shot(*args: Any, **kwargs: Any) -> None:
            self.off(event, one_shot)
            await _call(listener, *args, **kwargs)

        (self.on_public if public else self.on)(event, one_shot)

    def off(self, event: str, listener: Listener) -> None:
        _remove(self._listeners, event, listener)
        _remove(self._internal_listeners, event, listener)

    def off_public(self, event: str, listener: Listener) -> None:
        _remove(self._listeners, event, listener)

    def remove_public_listeners(self, event: str | None = None) -> None:
        if event is None:
            self._listeners.clear()
        else:
            self._listeners.pop(event, None)

    def remove_all_listeners(self, event: str | None = None) -> None:
        if event is None:
            self._listeners.clear()
            self._internal_listeners.clear()
            for waiters in self._waiters.values():
                for _, fut in waiters:
                    if not fut.done():
                        fut.cancel()
            self._waiters.clear()
            return
        self._listeners.pop(event, None)
        self._internal_listeners.pop(event, None)
        for _, fut in self._waiters.pop(event, []):
            if not fut.done():
                fut.cancel()

    def process(
        self, handler: Callable[[EventBatch], Awaitable[None] | None]
    ) -> Callable[[], None]:
        self._processors.append(handler)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._processors.remove(handler)

        return remove

    def spawn(
        self,
        coro: Coroutine[Any, Any, Any],
        *,
        listener: str,
        value: object,
        name: str | None = None,
    ) -> asyncio.Task[None]:
        """Run background work and report failures through the error event tree."""

        async def run() -> None:
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self._report_listener_error(listener, value, exc)

        task = asyncio.create_task(run(), name=name)
        return task

    def buffer(self) -> None:
        self._buffer_depth += 1

    async def flush(self) -> bool:
        if self._buffer_depth == 0:
            return False
        self._buffer_depth -= 1
        if self._buffer_depth:
            return False
        if not self._buffered:
            return True

        batch = {event: _consolidate(event, values) for event, values in self._buffered.items()}
        self._buffered.clear()
        self._ensure_dispatcher()
        await self._queue.put(batch)
        return True

    @property
    def queue_size(self) -> int:
        """Number of queued application events awaiting dispatch."""
        return self._queue.qsize()

    async def close(self) -> None:
        """Drain queued events and stop the dispatcher; a later emit can restart it."""
        if self._close_task is not None:
            if asyncio.current_task() is not self._dispatch_task:
                await self._close_task
            return
        self._closing = True
        dispatcher = self._dispatch_task
        if dispatcher is None:
            self._closing = False
            return
        self._close_task = asyncio.create_task(self._stop_dispatcher(dispatcher))
        if asyncio.current_task() is not dispatcher:
            await self._close_task

    async def _stop_dispatcher(self, dispatcher: asyncio.Task[None]) -> None:
        try:
            await self._queue.join()
            await self._queue.put(_STOP)
            await dispatcher
        finally:
            self._dispatch_task = None
            self._close_task = None
            self._closing = False

    def is_buffering(self) -> bool:
        return self._buffer_depth > 0

    def create_buffered_function(
        self, work: Callable[P, Awaitable[R]]
    ) -> Callable[P, Awaitable[R]]:
        async def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
            self.buffer()
            try:
                return await work(*args, **kwargs)
            finally:
                await self.flush()

        return wrapped

    async def emit(self, event: str, *args: Any, **kwargs: Any) -> bool:
        if self._closing:
            raise RuntimeError("event emitter is closing")
        any_triggered = self._resolve_waiters(event, args, kwargs)

        for listener in list(self._internal_listeners.get(event, [])):
            any_triggered = True
            try:
                await _call(listener, *args, **kwargs)
            except Exception as exc:
                await self._report_listener_error(event, _event_value(args, kwargs), exc)
                raise

        public_listeners = self._listeners.get(event, [])
        if public_listeners:
            any_triggered = True
            if self._buffer_depth and event in _BUFFERABLE_EVENTS:
                self._buffered[event].append(_event_value(args, kwargs))
            else:
                self._ensure_dispatcher()
                await self._queue.put((event, args, kwargs))
        return any_triggered

    def _resolve_waiters(self, event: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> bool:
        waiters = self._waiters.get(event)
        if not waiters:
            return False
        remaining: list[tuple[Callable[..., bool] | None, asyncio.Future[Any]]] = []
        triggered = False
        for predicate, fut in waiters:
            if fut.done():
                continue
            try:
                matches = predicate is None or bool(predicate(*args, **kwargs))
            except Exception as exc:
                fut.set_exception(exc)
                continue
            if matches:
                fut.set_result(args[0] if len(args) == 1 and not kwargs else (args, kwargs))
                triggered = True
            else:
                remaining.append((predicate, fut))
        if remaining:
            self._waiters[event] = remaining
        else:
            self._waiters.pop(event, None)
        return triggered

    def _ensure_dispatcher(self) -> None:
        if self._dispatch_task is None or self._dispatch_task.done():
            self._dispatch_task = asyncio.create_task(self._dispatch_loop(), name="pyleys.events")

    async def _dispatch_loop(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                if isinstance(item, _Stop):
                    return
                if isinstance(item, dict):
                    for handler in list(self._processors):
                        try:
                            await _call(handler, item)
                        except Exception as exc:
                            await self._report_listener_error("process", item, exc)
                    for event, payload in item.items():
                        await self._dispatch_public(event, (payload,), {})
                else:
                    event, args, kwargs = item
                    await self._dispatch_public(event, args, kwargs)
            finally:
                self._queue.task_done()

    async def _dispatch_public(
        self, event: str, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> None:
        for listener in list(self._listeners.get(event, [])):
            try:
                await _call(listener, *args, **kwargs)
            except Exception as exc:
                await self._report_listener_error(event, _event_value(args, kwargs), exc)

    async def _report_listener_error(self, event: str, value: object, error: Exception) -> None:
        if event.startswith("error"):
            asyncio.get_running_loop().call_exception_handler(
                {"message": "PyLeys error event handler failed", "exception": error}
            )
            return
        payload = EventError(listener=event, value=value, error=error)
        parts = event.split(".")
        error_events = ["error"]
        error_events.extend(
            "error." + ".".join(parts[:index]) for index in range(1, len(parts) + 1)
        )
        for error_event in error_events:
            await self._dispatch_public(error_event, (payload,), {})

    async def report_error(self, event: str, value: object, error: Exception) -> None:
        """Report a background failure using the same hierarchy as listener errors."""
        await self._report_listener_error(event, value, error)

    async def wait_for(
        self,
        event: str,
        *,
        predicate: Callable[..., bool] | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        fut = self.wait_for_future(event, predicate=predicate)
        try:
            if timeout_s is None:
                return await fut
            return await asyncio.wait_for(fut, timeout=timeout_s)
        finally:
            self._remove_waiter_future(event, fut)


async def _call(listener: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    result = listener(*args, **kwargs)
    if asyncio.iscoroutine(result) or isinstance(result, asyncio.Future):
        return await result
    return result


def _remove(mapping: dict[str, list[Listener]], event: str, listener: Listener) -> None:
    listeners = mapping.get(event)
    if not listeners:
        return
    with contextlib.suppress(ValueError):
        listeners.remove(listener)


def _event_value(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    return args[0] if len(args) == 1 and not kwargs else (args, kwargs)


def _consolidate(event: str, values: list[Any]) -> Any:
    if len(values) == 1:
        return values[0]
    first = values[0]
    if event == "messages.upsert" and all(
        hasattr(value, "messages") and hasattr(value, "type") and value.type == first.type
        for value in values
    ):
        return dataclasses.replace(first, messages=[m for value in values for m in value.messages])
    if all(isinstance(value, list) for value in values):
        return [item for value in values for item in value]
    if all(isinstance(value, Mapping) for value in values):
        merged: dict[Any, Any] = {}
        for value in values:
            merged.update(value)
        return merged
    return values
