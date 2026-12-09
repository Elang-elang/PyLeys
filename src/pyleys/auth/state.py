from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from .creds import AuthenticationCreds


class SignalKeyStore(Protocol):
    async def get(self, key_type: str, ids: list[str]) -> dict[str, Any]: ...

    async def list_ids(self, key_type: str) -> list[str]: ...

    async def list(self, key_type: str) -> dict[str, Any]: ...

    async def set(self, data: Mapping[str, Mapping[str, Any | None]]) -> None: ...

    async def clear(self) -> None: ...

    async def transact_with(
        self, records: Sequence[tuple[str, str]], work: Callable[[], Awaitable[Any]]
    ) -> Any: ...


class AuthStatePersistence(Protocol):
    creds: AuthenticationCreds
    keys: SignalKeyStore

    async def save_creds(self) -> None: ...


@dataclass(slots=True)
class AuthenticationState:
    creds: AuthenticationCreds
    keys: SignalKeyStore
