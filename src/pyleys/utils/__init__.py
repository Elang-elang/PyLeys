"""Shared helpers, mirroring Baileys' Utils layer."""

from __future__ import annotations

from .asyncio import cancel_suppress, ensure_task, promise_timeout, shielded
from .bytes import Crockford32, b64decode, b64encode, b64url_decode, b64url_encode
from .events import AsyncEventEmitter, EventBatch, Listener
from .json import dumps, loads

__all__ = [
    "AsyncEventEmitter",
    "Crockford32",
    "EventBatch",
    "Listener",
    "b64decode",
    "b64encode",
    "b64url_decode",
    "b64url_encode",
    "cancel_suppress",
    "dumps",
    "ensure_task",
    "loads",
    "promise_timeout",
    "shielded",
]
