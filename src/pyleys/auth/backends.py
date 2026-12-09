from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Mapping
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..exceptions import AuthError, AuthFileCorruptError
from ..utils import json as bufferjson
from .creds import AuthenticationCreds
from .lease import AuthLease
from .serde import creds_from_dict
from .state import SignalKeyStore
from .transaction import TransactionalSignalKeyStore
from .utils import init_auth_creds

_SINGLE_FILE_LOCKS: dict[Path, asyncio.Lock] = {}


class _SingleFileDocument:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self.lease = AuthLease(self.path)
        lock = _SINGLE_FILE_LOCKS.get(self.path)
        if lock is None:
            lock = asyncio.Lock()
            _SINGLE_FILE_LOCKS[self.path] = lock
        self.lock = lock

    async def read(self) -> dict[str, Any]:
        try:
            await asyncio.to_thread(os.chmod, self.path, 0o600)
            raw = await asyncio.to_thread(self.path.read_text, "utf-8")
        except FileNotFoundError:
            return {}
        try:
            value = bufferjson.loads(raw)
        except (ValueError, TypeError, UnicodeError) as exc:
            raise AuthFileCorruptError(f"auth file {self.path} contains invalid JSON") from exc
        if not isinstance(value, dict):
            raise AuthError(f"auth file {self.path} must contain a JSON object")
        return value

    async def write(self, value: dict[str, Any]) -> None:
        await asyncio.to_thread(self.path.parent.mkdir, parents=True, exist_ok=True, mode=0o700)
        data = bufferjson.dumps(value, indent=2)

        def write_private() -> None:
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
            )
            temp_path = Path(temp_name)
            try:
                os.chmod(temp_path, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(data)
                if self.path.exists():
                    backup_path = self.path.with_name(f"{self.path.name}.bak")
                    shutil.copyfile(self.path, backup_path)
                    os.chmod(backup_path, 0o600)
                os.replace(temp_path, self.path)
                os.chmod(self.path, 0o600)
            finally:
                temp_path.unlink(missing_ok=True)

        await asyncio.to_thread(write_private)


class SingleFileKeyStore:
    def __init__(self, document: _SingleFileDocument) -> None:
        self._document = document

    async def acquire_exclusive(self) -> None:
        await self._document.lease.acquire()

    async def release_exclusive(self) -> None:
        await self._document.lease.release()

    async def get(self, key_type: str, ids: list[str]) -> dict[str, Any]:
        async with self._document.lock:
            data = await self._document.read()
        keys = data.get("keys", {})
        entries = keys.get(key_type, {}) if isinstance(keys, dict) else {}
        return {key_id: entries.get(key_id) for key_id in ids}

    async def list_ids(self, key_type: str) -> list[str]:
        async with self._document.lock:
            data = await self._document.read()
        keys = data.get("keys", {})
        entries = keys.get(key_type, {}) if isinstance(keys, dict) else {}
        return sorted(entries) if isinstance(entries, dict) else []

    async def set(self, data: Mapping[str, Mapping[str, Any | None]]) -> None:
        async with self._document.lock:
            document = await self._document.read()
            keys = document.setdefault("keys", {})
            for key_type, entries in data.items():
                bucket = keys.setdefault(key_type, {})
                for key_id, value in entries.items():
                    if value is None:
                        bucket.pop(key_id, None)
                    else:
                        bucket[key_id] = value
                if not bucket:
                    keys.pop(key_type, None)
            await self._document.write(document)

    async def clear(self) -> None:
        async with self._document.lock:
            document = await self._document.read()
            document["keys"] = {}
            await self._document.write(document)


class SingleFileAuthState:
    """Persist credentials and Signal keys together in one JSON file."""

    def __init__(self, document: _SingleFileDocument, creds: AuthenticationCreds) -> None:
        self._document = document
        self.creds = creds
        self.keys: SignalKeyStore = TransactionalSignalKeyStore(SingleFileKeyStore(document))

    @classmethod
    async def load(cls, path: str | Path) -> SingleFileAuthState:
        document = _SingleFileDocument(path)
        try:
            async with document.lock:
                stored = await document.read()
            raw_creds = stored.get("creds")
            if raw_creds is not None and not isinstance(raw_creds, dict):
                raise AuthError("credentials in auth file must be a JSON object")
            creds = creds_from_dict(raw_creds) if raw_creds is not None else init_auth_creds()
            if raw_creds is None:
                await cls._save_initial_creds(document, creds)
        except AuthError:
            raise
        except Exception as exc:
            raise AuthError(f"failed to load auth file {document.path}: {exc}") from exc
        return cls(document, creds)

    @staticmethod
    async def _save_initial_creds(
        document: _SingleFileDocument, creds: AuthenticationCreds
    ) -> None:
        async with document.lock:
            stored = await document.read()
            stored["creds"] = asdict(creds)
            stored.setdefault("keys", {})
            await document.write(stored)

    async def save_creds(self) -> None:
        async with self._document.lock:
            stored = await self._document.read()
            stored["creds"] = asdict(self.creds)
            stored.setdefault("keys", {})
            await self._document.write(stored)


def _sqlite_connect(path: Path) -> sqlite3.Connection:
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    os.chmod(path, 0o600)
    connection = sqlite3.connect(path, timeout=30)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS pyleys_auth_creds (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS pyleys_auth_keys (key_type TEXT NOT NULL, key_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (key_type, key_id))"
    )
    return connection


class SQLiteKeyStore:
    def __init__(self, path: Path, lock: asyncio.Lock) -> None:
        self._path = path
        self._lock = lock
        self._lease = AuthLease(path)

    async def acquire_exclusive(self) -> None:
        await self._lease.acquire()

    async def release_exclusive(self) -> None:
        await self._lease.release()

    async def get(self, key_type: str, ids: list[str]) -> dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(self._get, key_type, ids)

    async def list_ids(self, key_type: str) -> list[str]:
        async with self._lock:
            return await asyncio.to_thread(self._list_ids, key_type)

    def _list_ids(self, key_type: str) -> list[str]:
        with closing(_sqlite_connect(self._path)) as connection:
            rows = connection.execute(
                "SELECT key_id FROM pyleys_auth_keys WHERE key_type = ? ORDER BY key_id",
                (key_type,),
            ).fetchall()
        return [row[0] for row in rows]

    def _get(self, key_type: str, ids: list[str]) -> dict[str, Any]:
        with closing(_sqlite_connect(self._path)) as connection:
            rows = connection.execute(
                "SELECT key_id, data FROM pyleys_auth_keys WHERE key_type = ?", (key_type,)
            ).fetchall()
        values = {key_id: bufferjson.loads(data) for key_id, data in rows}
        return {key_id: values.get(key_id) for key_id in ids}

    async def set(self, data: Mapping[str, Mapping[str, Any | None]]) -> None:
        async with self._lock:
            await asyncio.to_thread(self._set, data)

    def _set(self, data: Mapping[str, Mapping[str, Any | None]]) -> None:
        with closing(_sqlite_connect(self._path)) as connection, connection:
            for key_type, entries in data.items():
                for key_id, value in entries.items():
                    if value is None:
                        connection.execute(
                            "DELETE FROM pyleys_auth_keys WHERE key_type = ? AND key_id = ?",
                            (key_type, key_id),
                        )
                    else:
                        connection.execute(
                            "INSERT INTO pyleys_auth_keys (key_type, key_id, data) VALUES (?, ?, ?) "
                            "ON CONFLICT(key_type, key_id) DO UPDATE SET data = excluded.data",
                            (key_type, key_id, bufferjson.dumps(value)),
                        )

    async def clear(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._clear)

    def _clear(self) -> None:
        with closing(_sqlite_connect(self._path)) as connection, connection:
            connection.execute("DELETE FROM pyleys_auth_keys")


class SQLiteAuthState:
    """Persist credentials and Signal keys in a SQLite database."""

    def __init__(self, path: Path, creds: AuthenticationCreds) -> None:
        self.path = path
        self.creds = creds
        self._lock = asyncio.Lock()
        self.keys: SignalKeyStore = TransactionalSignalKeyStore(SQLiteKeyStore(path, self._lock))

    @classmethod
    async def load(cls, path: str | Path) -> SQLiteAuthState:
        database = Path(path).expanduser().resolve()
        await asyncio.to_thread(database.parent.mkdir, parents=True, exist_ok=True)
        try:
            raw_creds = await asyncio.to_thread(cls._read_creds, database)
            creds = creds_from_dict(raw_creds) if raw_creds else init_auth_creds()
        except Exception as exc:
            raise AuthError(f"failed to load auth database {database}: {exc}") from exc
        state = cls(database, creds)
        if raw_creds is None:
            await state.save_creds()
        return state

    @staticmethod
    def _read_creds(path: Path) -> dict[str, Any] | None:
        with closing(_sqlite_connect(path)) as connection:
            row = connection.execute("SELECT data FROM pyleys_auth_creds WHERE id = 1").fetchone()
        if row is None:
            return None
        data = bufferjson.loads(row[0])
        if not isinstance(data, dict):
            raise AuthError("stored credentials are not a JSON object")
        return data

    async def save_creds(self) -> None:
        await asyncio.to_thread(self._save_creds)

    def _save_creds(self) -> None:
        data = bufferjson.dumps(asdict(self.creds))
        with closing(_sqlite_connect(self.path)) as connection, connection:
            connection.execute(
                "INSERT INTO pyleys_auth_creds (id, data) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET data = excluded.data",
                (data,),
            )
