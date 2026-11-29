from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
from pathlib import Path

from pyleys import Browsers, SocketConfig, make_wa_client


async def main(phone_number: str) -> None:
    auth_file = Path(
        os.environ.get("PYLEYS_TEST_AUTH_FILE", "manual_tests/whatsapp/auth-android.json")
    ).expanduser()
    if auth_file.exists():
        raise FileExistsError(
            f"refusing to reuse pairing session {auth_file}; choose a fresh auth file"
        )
    client = await make_wa_client(
        auth_file=auth_file,
        config=SocketConfig(browser=Browsers.android()),
        store_path=auth_file.with_name("messages.sqlite3"),
    )

    def report_connection(update: object) -> None:
        connection = getattr(update, "connection", None)
        if connection:
            print(f"Connection: {connection}", flush=True)

    client.on("connection.update", report_connection)
    registration_task: asyncio.Task[object] | None = None
    try:
        registration_task = asyncio.create_task(
            client.wait_for(
                "creds.update",
                predicate=lambda creds: creds.registered is True,
                timeout_s=300,
            )
        )
        await asyncio.sleep(0)
        await client.connect()
        code = await client.request_pairing_code(phone_number)
        print(f"Pair this test device using code: {code}", flush=True)
        print("Keep this process running while entering the code on the phone.", flush=True)
        await registration_task
        print(
            "Protocol registration acknowledgment received; this does not confirm "
            "the phone finished linking. Check Linked devices; the connection stays "
            "open until this process is stopped.",
            flush=True,
        )
        await asyncio.Event().wait()
    finally:
        if registration_task is not None and not registration_task.done():
            registration_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await registration_task
        await client.disconnect()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Request a WhatsApp linked-device pairing code")
    parser.add_argument("phone_number", help="International phone number, digits with country code")
    try:
        asyncio.run(main(parser.parse_args().phone_number))
    except KeyboardInterrupt:
        print("Pairing listener stopped; saved auth remains available.")
