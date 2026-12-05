from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..auth.state import AuthStatePersistence
from ..socket import SocketConfig

if TYPE_CHECKING:
    from . import WhatsAppClient


async def make_wa_client(
    *,
    auth_folder: str | Path | None = None,
    auth_file: str | Path | None = None,
    auth_database: str | Path | None = None,
    config: SocketConfig | None = None,
    store_path: str | Path | None = None,
) -> WhatsAppClient:
    """Create a configured client and persist its device credentials automatically.

    The first call creates the device identity in ``auth_folder``; later calls load
    that same identity. The returned client is not connected until ``connect()``.
    """
    from . import WhatsAppClient

    selected = sum(value is not None for value in (auth_folder, auth_file, auth_database))
    if selected > 1:
        raise ValueError("choose only one of auth_folder, auth_file, or auth_database")
    auth_state: AuthStatePersistence
    if auth_file is not None:
        client, auth_state = await WhatsAppClient.from_auth_file(
            auth_file, config=config, store_path=store_path
        )
    elif auth_database is not None:
        client, auth_state = await WhatsAppClient.from_auth_database(
            auth_database, config=config, store_path=store_path
        )
    else:
        client, auth_state = await WhatsAppClient.from_auth_folder(
            str(auth_folder or "./auth"),
            config=config,
            store_path=str(store_path) if store_path else None,
        )

    async def save_creds(_creds: Any) -> None:
        await auth_state.save_creds()

    client.on("creds.update", save_creds)
    await auth_state.save_creds()
    return client
