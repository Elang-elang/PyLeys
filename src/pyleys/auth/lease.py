from __future__ import annotations

import asyncio
import errno
import importlib
import os
from pathlib import Path
from typing import Any, cast

from ..exceptions import AuthError


class AuthLease:
    """Cross-process exclusive lease for one persistent auth state."""

    def __init__(self, path: str | Path) -> None:
        auth_path = Path(path).expanduser().resolve()
        self.path = auth_path.with_name(f".{auth_path.name}.pyleys.lock")
        self._fd: int | None = None
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            if self._fd is not None:
                raise AuthError(f"auth state is already in use: {self.path}")
            await asyncio.to_thread(self._acquire_sync)

    def _acquire_sync(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self.path, flags, 0o600)
        try:
            os.chmod(self.path, 0o600)
            if os.name == "nt":
                msvcrt = cast(Any, importlib.import_module("msvcrt"))

                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if isinstance(exc, BlockingIOError) or exc.errno in {errno.EACCES, errno.EDEADLK}:
                raise AuthError(f"auth state is already in use: {self.path}") from exc
            raise
        self._fd = fd

    async def release(self) -> None:
        async with self._lock:
            fd, self._fd = self._fd, None
            if fd is not None:
                await asyncio.to_thread(self._release_sync, fd)

    @staticmethod
    def _release_sync(fd: int) -> None:
        try:
            if os.name == "nt":
                msvcrt = cast(Any, importlib.import_module("msvcrt"))

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
