from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from pathlib import Path

from pyleys import make_wa_client
from pyleys.messages import MessageUpsert, extract_message_text


async def main() -> None:
    target = os.environ["PYLEYS_TEST_TARGET_JID"].strip()
    if not target:
        raise ValueError("PYLEYS_TEST_TARGET_JID must not be empty")
    if "@" not in target:
        target = f"{target.lstrip('+')}@s.whatsapp.net"

    auth_file = Path(
        os.environ.get("PYLEYS_TEST_AUTH_FILE", "manual_tests/whatsapp/auth.json")
    ).expanduser()
    client = await make_wa_client(
        auth_file=auth_file,
        store_path=auth_file.with_name("messages.sqlite3"),
    )

    def show_connection(update: object) -> None:
        qr = getattr(update, "qr", None)
        connection = getattr(update, "connection", None)
        if qr:
            print("Scan this QR code with the account reserved for live tests:")
            print(qr)
        if connection:
            print(f"Connection: {connection}")

    client.on("connection.update", show_connection)
    open_task: asyncio.Task[object] | None = None
    reply_task: asyncio.Task[MessageUpsert] | None = None
    try:
        open_task = asyncio.create_task(
            client.wait_for(
                "connection.update",
                predicate=lambda update: update.connection == "open",
                timeout_s=180,
            )
        )
        await asyncio.sleep(0)
        await client.connect()
        await open_task

        marker = f"PYLEYS-LIVE-{uuid.uuid4().hex[:10]}"

        def is_test_reply(batch: MessageUpsert) -> bool:
            return any(
                item.key.remote_jid == target
                and not item.key.from_me
                and marker in (extract_message_text(item.message) or "")
                for item in batch.messages
            )

        reply_task = asyncio.create_task(
            client.wait_for("messages.upsert", predicate=is_test_reply, timeout_s=300)
        )
        await asyncio.sleep(0)
        await client.send_message(target, marker, wait_ack=True)
        print(f"Sent {marker}; reply to that message from the second account.")
        await reply_task
        print("Live text round trip succeeded.")
    finally:
        if open_task is not None and not open_task.done():
            open_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await open_task
        if reply_task is not None and not reply_task.done():
            reply_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reply_task
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
