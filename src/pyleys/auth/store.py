from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from collections.abc import Mapping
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

_FILE_LOCKS: dict[Path, asyncio.Lock] = {}


def _fix_filename(name: str) -> str:
    return name.replace("/", "__").replace(":", "-")


def _lock_for(path: Path) -> asyncio.Lock:
    lock = _FILE_LOCKS.get(path)
    if lock is None:
        lock = asyncio.Lock()
        _FILE_LOCKS[path] = lock
    return lock


async def _read_text(path: Path) -> str:
    await asyncio.to_thread(os.chmod, path, 0o600)
    return await asyncio.to_thread(path.read_text, "utf-8")


async def _write_text(path: Path, data: str) -> None:
    def write_private() -> None:
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        temp = Path(temp_name)
        try:
            os.chmod(temp, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(data)
            if path.name == "creds.json" and path.exists():
                backup_path = path.with_name(f"{path.name}.bak")
                shutil.copyfile(path, backup_path)
                os.chmod(backup_path, 0o600)
            os.replace(temp, path)
            os.chmod(path, 0o600)
        finally:
            temp.unlink(missing_ok=True)

    await asyncio.to_thread(write_private)


async def _unlink(path: Path) -> None:
    await asyncio.to_thread(path.unlink, missing_ok=True)  # py311+


class MultiFileKeyStore:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._lease = AuthLease(folder / "creds.json")

    async def acquire_exclusive(self) -> None:
        await self._lease.acquire()

    async def release_exclusive(self) -> None:
        await self._lease.release()

    async def get(self, key_type: str, ids: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key_id in ids:
            fn = self._folder / _fix_filename(f"{key_type}-{key_id}.json")
            try:
                lock = _lock_for(fn)
                async with lock:
                    raw = await _read_text(fn)
                out[key_id] = bufferjson.loads(raw)
            except FileNotFoundError:
                out[key_id] = None
            except (ValueError, TypeError, UnicodeError) as exc:
                raise AuthFileCorruptError(f"auth key file {fn} contains invalid JSON") from exc
        return out

    async def list_ids(self, key_type: str) -> list[str]:
        prefix = f"{_fix_filename(key_type)}-"
        paths = await asyncio.to_thread(lambda: list(self._folder.glob(f"{prefix}*.json")))
        return sorted(
            path.name[len(prefix) : -5].replace("__", "/").replace("-", ":")
            for path in paths
            if path.name.startswith(prefix)
        )

    async def set(self, data: Mapping[str, Mapping[str, Any | None]]) -> None:
        tasks: list[asyncio.Task[None]] = []
        for category, items in data.items():
            for key_id, value in items.items():
                fn = self._folder / _fix_filename(f"{category}-{key_id}.json")
                if value is None:
                    tasks.append(asyncio.create_task(self._remove(fn)))
                else:
                    tasks.append(asyncio.create_task(self._write(fn, value)))
        if tasks:
            await asyncio.gather(*tasks)

    async def clear(self) -> None:
        for p in self._folder.glob("*.json"):
            if p.name == "creds.json":
                continue
            await self._remove(p)

    async def _write(self, path: Path, obj: Any) -> None:
        lock = _lock_for(path)
        async with lock:
            await _write_text(path, bufferjson.dumps(obj))

    async def _remove(self, path: Path) -> None:
        lock = _lock_for(path)
        async with lock:
            await _unlink(path)


class MultiFileAuthState:
    """
    Baileys-style multi-file auth state.

    - `creds.json` stores the credential bundle.
    - key material is stored as `{type}-{id}.json` files.
    """

    def __init__(self, folder: Path, creds: AuthenticationCreds) -> None:
        self.folder = folder
        self.creds = creds
        self.keys: SignalKeyStore = TransactionalSignalKeyStore(MultiFileKeyStore(folder))

    @classmethod
    async def load(cls, folder: str | Path) -> MultiFileAuthState:
        p = Path(folder).expanduser()
        await asyncio.to_thread(p.mkdir, parents=True, exist_ok=True, mode=0o700)
        await asyncio.to_thread(os.chmod, p, 0o700)

        creds_path = p / "creds.json"
        if creds_path.exists():
            try:
                lock = _lock_for(creds_path)
                async with lock:
                    raw = await _read_text(creds_path)
                try:
                    d = bufferjson.loads(raw)
                except (ValueError, TypeError, UnicodeError) as exc:
                    raise AuthFileCorruptError(
                        f"auth file {creds_path} contains invalid JSON"
                    ) from exc
                if not isinstance(d, dict):
                    raise AuthFileCorruptError("creds.json did not contain an object")
                creds = creds_from_dict(d)
            except AuthFileCorruptError:
                raise
            except Exception as e:  # pragma: no cover
                raise AuthError(f"failed to load creds from {creds_path}: {e}") from e
        else:
            creds = init_auth_creds()

        return cls(p, creds)

    async def save_creds(self) -> None:
        creds_path = self.folder / "creds.json"
        lock = _lock_for(creds_path)
        async with lock:
            await _write_text(creds_path, bufferjson.dumps(asdict(self.creds), indent=2))
