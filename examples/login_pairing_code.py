from __future__ import annotations

import asyncio
import os
from pathlib import Path

from pyleys import WhatsAppClient


async def main() -> None:
    auth_dir = Path(os.environ.get("PYLEYS_AUTH_DIR", "./auth")).expanduser().resolve()
    phone_number = (
        "6285794219177"  # await asyncio.to_thread(input, "Phone number with country code: ")
    )
    client, auth_state = await WhatsAppClient.from_auth_folder(str(auth_dir))

    async def on_creds_update(_creds) -> None:
        await auth_state.save_creds()

    async def on_update(update) -> None:
        if update.connection:
            print("connection:", update.connection)
        if update.last_disconnect:
            print("connection error:", update.last_disconnect)

    client.on("creds.update", on_creds_update)
    client.on("connection.update", on_update)

    await client.connect()
    code = await client.request_pairing_code(phone_number)
    if code is None:
        print("This auth state is already linked; no pairing code was requested.")
        return
    print("Enter this code in WhatsApp -> Settings -> Linked devices -> Link with phone number:")
    print(code)
    print("Waiting for pairing to finish. Keep this process running.")
    try:
        while not client.socket.auth.creds.registered:
            await asyncio.sleep(1)
        await auth_state.save_creds()
        print("Pairing complete; credentials saved in", auth_dir)
        await asyncio.Event().wait()
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
