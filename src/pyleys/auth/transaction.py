from __future__ import annotations

import asyncio
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from collections.abc import (
    Set as AbstractSet,
)
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar, cast


class _KeyStoreBackend(Protocol):
    async def get(self, key_type: str, ids: list[str]) -> dict[str, Any]: ...

    async def set(self, data: Mapping[str, Mapping[str, Any | None]]) -> None: ...

    async def clear(self) -> None: ...

    async def list_ids(self, key_type: str) -> list[str]: ...


T = TypeVar("T")
KeyRecord = tuple[str, str]


@dataclass(slots=True)
class _KeyTransaction:
    owner: int
    scope: frozenset[KeyRecord]
    pending: dict[str, dict[str, Any | None]] = field(default_factory=dict)


_current_transaction: ContextVar[_KeyTransaction | None] = ContextVar(
    "pyleys_key_transaction", default=None
)


class TransactionalSignalKeyStore:
    """Record-scoped transaction adapter for an auth key store."""

    def __init__(self, store: _KeyStoreBackend) -> None:
        self._store = store
        self._locks = tuple(asyncio.Lock() for _ in range(64))

    async def acquire_exclusive(self) -> None:
        acquire = getattr(self._store, "acquire_exclusive", None)
        if acquire is not None:
            await acquire()

    async def release_exclusive(self) -> None:
        release = getattr(self._store, "release_exclusive", None)
        if release is not None:
            await release()

    async def get(self, key_type: str, ids: list[str]) -> dict[str, Any]:
        records = {(key_type, key_id) for key_id in ids}
        transaction = self._active_transaction(records)
        if transaction is not None:
            values = await self._store.get(key_type, ids)
            for key_id in ids:
                if key_id in transaction.pending.get(key_type, {}):
                    values[key_id] = transaction.pending[key_type][key_id]
            return values
        async with self._locked(records):
            return await self._store.get(key_type, ids)

    async def set(self, data: Mapping[str, Mapping[str, Any | None]]) -> None:
        records = {(key_type, key_id) for key_type, rows in data.items() for key_id in rows}
        transaction = self._active_transaction(records)
        if transaction is not None:
            for key_type, rows in data.items():
                transaction.pending.setdefault(key_type, {}).update(rows)
            return
        async with self._locked(records):
            await self._store.set(data)

    async def clear(self) -> None:
        transaction = _current_transaction.get()
        if transaction is not None and transaction.owner == id(self):
            raise RuntimeError("clear() cannot run inside a record-scoped key transaction")
        async with AsyncExitStack() as stack:
            for lock in self._locks:
                await stack.enter_async_context(lock)
            await self._store.clear()

    async def list_ids(self, key_type: str) -> list[str]:
        transaction = _current_transaction.get()
        if transaction is not None and transaction.owner == id(self):
            raise RuntimeError("list_ids() cannot run inside a record-scoped key transaction")
        list_ids = getattr(self._store, "list_ids", None)
        if list_ids is None:
            raise NotImplementedError("the underlying key store does not support list_ids()")
        async with AsyncExitStack() as stack:
            for lock in self._locks:
                await stack.enter_async_context(lock)
        list_ids_fn = cast(Callable[[str], Awaitable[list[str]]], list_ids)
        return await list_ids_fn(key_type)

    async def list(self, key_type: str) -> dict[str, Any]:
        ids = await self.list_ids(key_type)
        return await self.get(key_type, ids)

    async def transact_with(
        self, records: Sequence[KeyRecord], work: Callable[[], Awaitable[T]]
    ) -> T:
        scope = frozenset(records)
        current = _current_transaction.get()
        if current is not None:
            if current.owner == id(self) and scope.issubset(current.scope):
                return await work()
            raise RuntimeError("nested key transactions must stay within the outer record scope")

        async with self._locked(scope):
            transaction = _KeyTransaction(owner=id(self), scope=scope)
            token = _current_transaction.set(transaction)
            try:
                result = await work()
                if transaction.pending:
                    await self._store.set(transaction.pending)
                return result
            finally:
                _current_transaction.reset(token)

    def _active_transaction(self, records: AbstractSet[KeyRecord]) -> _KeyTransaction | None:
        transaction = _current_transaction.get()
        if transaction is None or transaction.owner != id(self):
            return None
        if not records.issubset(transaction.scope):
            raise RuntimeError("key access is outside the declared transaction records")
        return transaction

    @asynccontextmanager
    async def _locked(self, records: AbstractSet[KeyRecord]) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            indexes = sorted({hash(record) % len(self._locks) for record in records})
            for index in indexes:
                await stack.enter_async_context(self._locks[index])
            yield
