# PyLeys API Reference (English)

<p align="center">
  <a href="../id/API_REFERENCE.md">Bahasa Indonesia</a> ·
  <a href="API_REFERENCE.md"><b>English</b></a>
</p>

Public API documentation for async PyLeys applications. The examples use PyLeys' Pythonic API names and Baileys-inspired event model.

> APIs and protocol behavior may change as WhatsApp evolves. See [README](README.md) for capabilities, limitations, and project information.

## Contents

- [Install and import](#install-and-import)
- [Quickstart](#quickstart)
- [Socket configuration](#socket-configuration)
- [Authentication and session persistence](#authentication-and-session-persistence)
- [Events](#events)
- [Message model](#message-model)
- [Sending messages](#sending-messages)
- [Downloading media](#downloading-media)
- [Groups](#groups)
- [Communities](#communities)
- [Newsletters and Business](#newsletters-and-business)
- [Profiles, status, receipts, and presence](#profiles-status-receipts-and-presence)
- [History and app state](#history-and-app-state)
- [Calls](#calls)
- [Public data types](#public-data-types)
- [Errors](#errors)
- [Low-level API](#low-level-api)

## Install and import

PyLeys requires Python 3.11 or newer. From a PyLeys checkout:

```sh
python -m pip install -e .
```

The standalone terminal CLI is installed separately with `python -m pip install pyleys-cli`.

The main imports come from the `pyleys` package:

```python
from pyleys import (
    Browsers,
    Devices,
    MessageUpsert,
    SocketConfig,
    WAClient,
    make_wa_client,
)
from pyleys.messages import extract_message_text
```

`extract_message_text()` is exported by `pyleys.messages`, not by the `pyleys` root.

## Quickstart

`make_wa_client()` creates the client, loads session persistence, and installs automatic credential persistence. The client is not connected until `connect()` is called.

```python
import asyncio

from pyleys import ConnectionUpdate, Devices, MessageUpsert, SocketConfig, make_wa_client
from pyleys.messages import extract_message_text


async def main() -> None:
    client = await make_wa_client(
        auth_folder="./auth",
        config=SocketConfig(
            browser=Devices.mac_os.chrome(),
            country_code="ID",
        ),
    )

    async def on_connection(update: ConnectionUpdate) -> None:
        if update.qr:
            print("Scan QR:", update.qr)
        if update.connection:
            print("Connection:", update.connection)

    async def on_messages(upsert: MessageUpsert) -> None:
        for message in upsert.messages:
            text = extract_message_text(message.message)
            if text:
                print(message.key.remote_jid, text)

    client.on("connection.update", on_connection)
    client.on("messages.upsert", on_messages)
    await client.connect()

    try:
        await asyncio.Event().wait()
    finally:
        await client.disconnect()


asyncio.run(main())
```

For phone-number pairing, call `await client.request_pairing_code(phone_number)` after `connect()` has opened the socket, then enter the code in WhatsApp → Linked devices → Link with phone number. PyLeys returns a code only after WhatsApp accepts the request. A rejection raises `PairingRequestError` with the server `code`, `text`, `backoff`, and conservative `category` (`rate_limited`, `phone_pairing_unavailable`, `ambiguous_bad_request`, `client_compatibility`, `device_profile_rejected`, or `server_rejected`). A 400 `bad-request` is deliberately ambiguous; it does not prove that the selected profile was rejected. Pass `safety=True` to skip the request when the auth state is already registered or has a linked identity (`creds.me`).

## Socket configuration

`SocketConfig` controls the connection and client identity. Timeout and interval values are in seconds.

| Field | Default | Description |
| --- | --- | --- |
| `ws_url` | WhatsApp WebSocket URL | Connection endpoint. |
| `version` | `"latest"` | Fetches the current WhatsApp Web revision from `sw.js` on first connect. May be set to an explicit version tuple to pin a version. |
| `browser` | `Browsers.mac_os()` | **Recommended:** `DeviceIdentity` from `Devices`; `Browsers` tuples remain supported for compatibility. |
| `country_code` | `"US"` | Client country code. |
| `connect_timeout_s` | `20.0` | Connection/handshake timeout. |
| `max_size` | `67108864` | Maximum WebSocket frame size in bytes; `None` disables the limit. |
| `keep_alive_interval_s` | `30.0` | Protocol keepalive interval. |
| `auto_reconnect` | `True` | Reconnect after an unexpected connection close. |
| `reconnect_delay_s` | `1.0` | Initial reconnect delay. |
| `reconnect_max_delay_s` | `30.0` | Maximum reconnect delay. |
| `sync_full_history` | `True` | History sync setting used during handshake. |
| `verify_certificates` | `True` | Verify Noise certificates. |
| `headers` | `{}` | Additional WebSocket headers. |

The public version fetcher is async and returns a `(major, minor, revision)` tuple:

```python
from pyleys import get_latest_version

version = await get_latest_version()
```

With the default `version="latest"`, PyLeys fetches the revision during the first
`connect()` and reuses it for reconnects on that socket. Fetching requires internet
access to `web.whatsapp.com/sw.js`. For offline use or a pinned version, pass an explicit
tuple such as `SocketConfig(version=(2, 3000, revision))`.

### Device profiles: `Devices` (recommended)

Use `Devices` to choose the companion identity PyLeys advertises during linking.
The configuration groups profiles by operating system, then selects an app
(`app()`), desktop (`desktop()`), or a specific browser. The listed profiles have
been tested for WhatsApp linking:

| Profile | Example |
| --- | --- |
| Android, iOS, and iPad apps | `Devices.android.app()`, `Devices.ios.app()`, `Devices.ipad.app()` |
| Windows, Linux, and macOS desktop | `Devices.windows.desktop()`, `Devices.linux.desktop()`, `Devices.mac_os.desktop()` |
| Chrome OS, Windows, Linux, and macOS browsers | `Devices.chrome_os.chrome()`, `Devices.windows.edge()`, `Devices.linux.firefox()`, `Devices.mac_os.safari()` |

Browser profiles use the Web identity. With full history enabled, Windows Desktop
uses the Web user-agent with the `WIN_HYBRID` subplatform; macOS Desktop advertises
`MACOS` with `DARWIN`. App profiles use their platform-specific user-agent and omit
`webInfo`. Their pairing-code display is a browser-style label (`Chrome (Android)`,
for example), while the handshake platform fields identify the requested app profile.
PyLeys uses the generic web companion ID for App pairing; the native Android ID
requires server-side attestation, which PyLeys does not implement.

```python
Devices.android.app()
Devices.ios.app()
Devices.ipad.app()
Devices.windows.desktop()
Devices.mac_os.safari()
Devices.linux.desktop()
Devices.chrome_os.chrome()
```

Desktop profiles expose `.browsers` and builders `.chrome()`, `.safari()`,
`.firefox()`, `.opera()`, and `.edge()`. App profiles expose only `.app()`; using
an unsupported browser, OS, or manually constructed identity raises `ValueError`
before the handshake is encoded.

### Legacy browser helpers: `Browsers`

`Browsers` remains available for existing code and returns the legacy
`(operating_system, browser_name)` tuple. Use typed `Devices` profiles for new code.

```python
Browsers.mac_os("Chrome")
Browsers.appropriate("Chrome")
```

Both helpers configure a companion handshake; they do not run the installed
WhatsApp application.

## Authentication and session persistence

### `make_wa_client()`

```python
await make_wa_client(
    *,
    auth_folder=None,
    auth_file=None,
    auth_database=None,
    config=None,
    store_path=None,
) -> WAClient
```

Choose at most one auth backend. If none is provided, PyLeys uses the `./auth` folder. The function returns a `WAClient` with automatic credential persistence installed.

| Argument | Meaning |
| --- | --- |
| `auth_folder` | Multi-file auth compatible with the Baileys layout. |
| `auth_file` | One JSON file for credentials and Signal keys. |
| `auth_database` | SQLite database for credentials and Signal keys. |
| `config` | `SocketConfig`; a default is created when omitted. |
| `store_path` | Separate or shared chat-cache location, depending on the backend. |

Passing more than one auth backend raises `ValueError`.

### Manual constructors

Use these class constructors when you need to manage persistence yourself. Each returns a `(client, auth_state)` tuple:

```python
client, auth_state = await WAClient.from_auth_folder(
    "./auth", config=SocketConfig(), store_path="./cache.sqlite3"
)
client, auth_state = await WAClient.from_auth_file("./session.json")
client, auth_state = await WAClient.from_auth_database("./session.sqlite3")
```

Subscribe to `creds.update` and call `save_creds()`:

```python
async def on_creds_update(_creds) -> None:
    await auth_state.save_creds()


client.on("creds.update", on_creds_update)
```

Signal keys are written through the same backend key store. Auth layouts:

| Backend | Contents |
| --- | --- |
| `MultiFileAuthState` | `creds.json` and separate key files in a folder. |
| `SingleFileAuthState` | Credentials and keys in one JSON file. |
| `SQLiteAuthState` | Credentials and keys in SQLite tables. |

`auth_state.keys` provides `get(key_type, ids)`, `list_ids(key_type)`,
`list(key_type)`, `set(mapping)`, `clear()`, and `transact_with(records, work)`.
`list_ids()` returns stored key IDs for one category. `transact_with()` stages
key writes for the declared `(key_type, key_id)` records and commits them only
when `work` returns successfully; it does not make a multi-file commit atomic.

Auth files and databases are protected with restrictive filesystem permissions and atomic file replacement where applicable. Their contents are not encrypted by PyLeys; protect the directory and backups. `auth_folder` stores the default chat cache in `pyleys.sqlite3` inside the auth folder. For `auth_file`, the default cache is `pyleys.sqlite3` beside the auth file. `auth_database` also uses that database for the chat cache unless `store_path` is provided.

`SQLiteStore` serves reads from memory. Its `upsert_chat()`, `upsert_contact()`, `add_message()`, and `close()` methods are async and perform SQLite work in a worker thread. The client factories also load the initial cache off the event loop.

Every auth layout contains session secrets. Keep it out of commits, logs, and unnecessary access.

## Events

Listeners are registered with `client.on(event, handler)`. Callbacks may be regular or async functions; application callbacks are dispatched asynchronously in FIFO order.

Handlers can be registered directly or with a decorator. Direct calls still return `None`; the decorator returns the same handler function.

```python
async def on_messages(upsert: MessageUpsert) -> None:
    print(len(upsert.messages))


client.on("messages.upsert", on_messages)


@client.on("messages.upsert")
async def log_messages(upsert: MessageUpsert) -> None:
    print("batch:", upsert.type)
```

### Standard events

Standard event names are available as `EventName` for autocomplete. The labels are Baileys-compatible; PyLeys also has events such as `message.decrypted`, `stanza.call`, `app_state.sync`, and `node`.

| Event | When PyLeys emits it |
| --- | --- |
| `connection.update`, `creds.update` | Connection and credential changes. |
| `messaging-history.set`, `messaging-history.status` | History-sync batches; `complete` is emitted when progress reaches 100%. |
| `chats.upsert`, `chats.update`, `chats.delete`, `chats.lock` | Chats from history and chat changes processed from app-state sync. |
| `contacts.upsert`, `contacts.update`, `lid-mapping.update` | Contact changes or PN/LID mappings from app-state sync. |
| `presence.update` | Received presence stanza. |
| `messages.upsert`, `messages.delete`, `messages.update`, `messages.reaction` | Incoming messages, revokes, edits, and reactions recognized from decrypted messages. |
| `message-receipt.update` | Received delivery/read/play receipts. |
| `groups.upsert`, `groups.update`, `group-participants.update` | Fetched group metadata and group/member changes through the PyLeys API. |
| `group.join-request` | Result of approving or rejecting a group join request. |
| `group.member-tag.update` | Group member-tag protocol message. |
| `blocklist.set`, `blocklist.update` | Blocklist fetch results and changes through the block/unblock API. |
| `call` | Incoming call offer; `stanza.call` still provides the raw node. |
| `labels.edit`, `labels.association` | Label mutations recognized from app-state sync. |
| `newsletter.reaction`, `newsletter.view`, `newsletter-participants.update`, `newsletter-settings.update` | Channel/newsletter updates processed by PyLeys. |
| `settings.update` | Account settings recognized from app-state sync. |
| `message-capping.update` | MEX `MessageCappingInfoNotification`. |
| `messages.media-update` | Media re-upload response containing encrypted media or an error. |

`ConnectionUpdate.is_new_login` marks the `pair-success` protocol stanza; it is not confirmation that the primary phone has finished showing the linked device. For code pairing, PyLeys marks credentials as `registered` only after a `companion_finish` IQ response of type `result`. Still verify the device appears under **Linked devices** before declaring pairing complete.

The `history.sync` event was renamed to `messaging-history.set` to match Baileys. PyLeys-specific events remain available and are not part of that standard list.

```python
from pyleys import EventName


def on_presence(event) -> None:
    print(event)


client.on("presence.update", on_presence)
```

Some event payloads are still `dict`/`list` values with parsed Python data. Fully typed payloads are available for `messages.upsert`, `connection.update`, `message.decrypted`, and `stanza.call`.

`MessageUpsert.type` is `"notify"` or `"append"`. Use keys and timestamps for deduplication/replay policy; do not assume every new message arrives as `notify`.

### Managing listeners

```python
client.on("messages.upsert", on_messages)
client.once("connection.update", on_first_update)
client.off("messages.upsert", on_messages)
client.remove_all_listeners("messages.upsert")
```

- `once()` removes the listener after one matching event.
- `off()` removes one application listener.
- `remove_all_listeners(event=None)` removes listeners for that event, or all events when `None`.
- `wait_for(event, predicate=None, timeout_s=None)` returns the event payload. A timeout raises `TimeoutError`.
- `iter_messages()` creates an async iterator of `MessageUpsert`; create it before `connect()` so early events are not missed.

```python
messages = client.iter_messages()
await client.connect()
async for batch in messages:
    for message in batch.messages:
        print(message.key.remote_jid)
```

### Event buffering

`buffer()` holds mergeable state events. `await flush()` closes one buffer level and dispatches a batch when ready. Public event delivery uses a bounded FIFO queue (256 batches); a slow listener applies backpressure instead of growing memory without limit. `client.event_queue_size` reports the current backlog. `process(handler)` receives a mapping of consolidated events and returns a function that removes the processor. `create_buffered_function(work)` wraps an async function so events emitted during the operation are grouped.

Use these APIs only when an application needs state-change batching; `on()` listeners are enough for most bots.

Application listener and processor failures are reported as `EventError` through `error` and the matching hierarchical event, then dispatch continues. A failing internal protocol handler is reported the same way and then re-raised so protocol processing retains its failure behavior. For example, a failing `messages.upsert` handler emits `error`, `error.messages`, and `error.messages.upsert` with the same payload. A failing error handler is sent to the asyncio loop exception handler.

```python
from pyleys import EventError


@client.on("error.messages.upsert")
def on_message_handler_error(failure: EventError) -> None:
    print(failure.listener, failure.value, failure.error)
```

Additional protocol events such as `node`, `node.outgoing`, `node.unhandled`, `presence`, `app_state.sync`, and `stanza.<tag>` are available for low-level observation.

## Message model

`MessageUpsert.messages` contains `WAMessage` values:

| Field | Type | Description |
| --- | --- | --- |
| `key` | `WAMessageKey` | Message and chat identity. |
| `message_timestamp` | `int` | Unix timestamp. |
| `message` | WAProto `Message` | Decrypted protobuf. |
| `push_name` | `str \| None` | Display name supplied by WhatsApp. |
| `quoted_message` | `QuotedMessage \| None` | Quoted/replied message with key and text. |

`WAMessageKey` contains `remote_jid`, `id`, `from_me`, an optional `participant` for group messages, and `server_id` for newsletter posts when available.

```python
from pyleys.messages import extract_message_text


async def on_messages(batch: MessageUpsert) -> None:
    for item in batch.messages:
        print(item.key.remote_jid, item.key.from_me, item.key.id)
        print(extract_message_text(item.message))
        if item.quoted_message:
            print("quoted:", item.quoted_message.text)
```

`extract_message_text()` returns recognized text and supported captions/placeholders. For other fields, access the `item.message` protobuf directly.

`quoted_message.text` contains the quoted message's text/caption. For the raw protobuf, use `quoted_message.message`; `quoted_message.key` contains the quoted message's `remote_jid`, `id`, `from_me`, and `participant`.

## Sending messages

`send_message()` is the single public entry point for sending messages:

```python
message_id = await client.send_message(jid, {"text": "Hello"})
```

The `content` argument is a mapping containing exactly one message type. Text is sent as `{"text": ...}`; plain strings are rejected. Media accepts bytes-like values, `pathlib.Path`, a local path string, or an HTTP(S) URL.

| Mapping content | Value | Relevant options |
| --- | --- | --- |
| `{"text": ...}` | `str` | `mentions` with a list of JIDs; `mention_all=True` tags every group participant. |
| `{"image": ...}` | `bytes \| Path` | `caption`, `mimetype`, `upload_timeout_s`, `mentions`, `mention_all`, `view_once`. |
| `{"audio": ...}` | `bytes \| Path` | `mimetype`, `seconds`, `ptt`, `upload_timeout_s`, `mentions`, `mention_all`, `view_once`. `ptt=True` sends a voice note. |
| `{"voice_note": ...}` | `bytes \| Path` | `mimetype`, `seconds`, `waveform`, `upload_timeout_s`, `mentions`, `mention_all`, `view_once`. |
| `{"video": ...}` | `bytes \| Path` | `caption`, `mimetype`, `seconds`, dimensions, `gif_playback`, thumbnail, `mentions`, `mention_all`, `view_once`. |
| `{"document": ...}` | `bytes \| Path` | `caption`, `mimetype`, `filename`, `title`, `page_count`, timeout. |
| `{"sticker": ...}` | `bytes \| Path` | `mimetype`, dimensions, `is_animated`, `is_lottie`, `accessibility_label`, `creator`, `name_pack`, `ai_creator`, `emojis`, `pack_id`, optional `audio`, `seconds`, `waveform`, thumbnail, and timeout. |
| `{"location": {...}}` | mapping | `latitude`, `longitude`, `name`, `address`, `comment`. |
| `{"contact": {...}}` | mapping | `display_name`, `vcard`. |
| `{"contacts": [...]}` | list of tuples | `[(display_name, vcard), ...]`, optional `display_name`. |
| `{"poll": {...}}` | mapping | `name`, `options`, optional `selectable_count`. At least two unique options. |
| `{"event": {...}}` | mapping | Group event with `name`, `start_time` (Unix seconds), optional `end_time`, `description`, `location`, `join_link`, and guest/reminder settings. |
| `{"event_invite": {...}}` | mapping | Events v2 invite with a WhatsApp-created `event_id`, `event_title`, and `start_time`; may include caption, location, call link, thumbnail, and status. PyLeys does not create Events v2 on the server. |
| `{"product": {...}}` | mapping | Catalog product card: product snapshot, `business_owner_jid`, optional catalog metadata, body/footer. PyLeys uploads the product image from bytes or `Path`. Requires an active WhatsApp Business catalog. |
| `{"buttons": {...}}` | mapping | `text`, 1–3 `buttons` with `text` and `id`; optional `header` and `footer`. Classic button format. |
| `{"list": {...}}` | mapping | `description`, `button_text`, `sections`; each row has `title` and `row_id`. |
| `{"native_flow": {...}}` | mapping | `text`, `buttons` with protocol names and `params`; helpers exist for reply, URL, copy, call, and single-select. |
| `{"template_buttons": {...}}` | mapping | `text`, up to 3 `reply`, `url`, or `call` buttons; hydrated template format. |
| `{"interactive": {...}}` | mapping | WAProto `InteractiveMessage` shape in snake_case; supports more detailed native-flow/carousel payloads. |
| `{"carousel": {...}}` | mapping | `body`, 2–10 `cards` in `InteractiveMessage` shape; cards must include prepared media headers. |
| `{"rich_html": {...}}` | mapping | `html`, optional `title`, `trusted_sources`, and `force_forwarded`; experimental Rich Response HTML. **May not work on some devices or WhatsApp versions.** HTML limit is 256 KiB. |
| `{"rich_response": {...}}` | mapping | Raw Rich Response `sections` plus optional `submessages`, `title`, and `force_forwarded`. **May not work on some devices or WhatsApp versions.** |
| `{"raw_message": ...}` | WAProto `Message` | Send an already-built message protobuf through PyLeys' message path. Not available for Status. |
| `{"reaction": {...}}` | mapping | `key: WAMessageKey`, `text`. |
| `{"edit": {...}}` | mapping | `key: WAMessageKey`, `text`. |
| `{"delete": ...}` | `WAMessageKey` | Target message to delete. |
| `{"pin": ...}` | `WAMessageKey` | Pin with `type=1` and `time` 86400 (24 hours), 604800 (7 days), or 2592000 (30 days); `type=2` unpins. |

For an already-built WAProto message, use `relay_message()` directly:

```python
from pyleys.proto import WAProto_pb2 as proto

message = proto.Message(conversation="Prepared protobuf")
await client.relay_message(jid, message, wait_ack=True)
```

Sticker `creator`, `name_pack`, `pack_id`, and `emojis` are written to the WebP EXIF pack data. This metadata edit buffers the sticker and is limited to local files up to 8 MiB. `is_lottie`, `accessibility_label`, and `ai_creator` map to their sticker protobuf fields.

Media inputs are staged and encrypted to temporary files, then uploaded in bounded chunks. If both `ffmpeg` and `ffprobe` are on `PATH`, PyLeys normalizes images to JPEG, voice notes and sticker audio to OGG/Opus, videos to MP4, and raster stickers to WebP. Lottie stickers are passed through. Missing FFmpeg keeps the existing behavior; when the toolchain is present but a required conversion fails, `MediaConversionError` is raised and the message is not uploaded. Missing waveforms are generated for voice notes and sticker audio when possible. Ordinary audio and documents keep their input format. Media downloads never invoke FFmpeg.

### Message builder

`MessageBuilder` provides helpers that return a ready-to-send payload. Chainable
classes such as `ButtonMessage`, `ListMessage`, `ImageMessage`, and
`EventMessage` are available from `pyleys.messages` for more dynamic payloads.
Every builder returns a plain mapping; media upload, validation, and quoting are
still handled by `send_message()`.

```python
from pathlib import Path

from pyleys import MessageBuilder
from pyleys.messages import ButtonMessage

payload = ButtonMessage().text("Choose an answer").button("Yes", "yes").button("No", "no").build()
await client.send_message(jid, payload)

payload = MessageBuilder.image(
    Path("photo.jpg"),
    caption="Photo",
    quoted=incoming,
)
await client.send_message(jid, payload)

payload = MessageBuilder.sticker(
    Path("sticker.webp"),
    audio=Path("sticker-audio.ogg"),
    seconds=2,
)
await client.send_message(jid, payload)
```

Helpers cover every type supported by `send_message()`, including media,
buttons/lists, events, products, rich/carousel messages, polls, locations,
contacts, and reaction/edit/delete/pin operations. Advanced options can be
passed as helper keywords or through `.options(...)` on chainable classes.
Payments are not supported by `send_message()` and therefore have no builder.

Media payload examples:

```python
from pathlib import Path

await client.send_message(jid, {"image": Path("photo.jpg"), "caption": "Photo"})
await client.send_message(jid, {"audio": Path("song.mp3")})
await client.send_message(jid, {"audio": Path("note.ogg"), "ptt": True})
await client.send_message(
    jid,
    {
        "sticker": Path("sticker.webp"),
        "audio": Path("sticker-audio.ogg"),  # Ogg/Opus
        "seconds": 2,
        "is_animated": True,
        "creator": "PyLeys",
        "name_pack": "Demo pack",
        "ai_creator": True,
    },
)
await client.send_message(
    jid, {"text": "Hello @6281234567890"}, mentions=["6281234567890@s.whatsapp.net"]
)
await client.send_message(jid, {"image": Path("photo.jpg"), "view_once": True})
await client.send_message(jid, {"document": Path("report.pdf"), "filename": "report.pdf"})
await client.send_message(jid, {"location": {"latitude": -6.2, "longitude": 106.8}})
```

Quoted replies use the common `quoted` option. It may be a `WAMessage` received
from `messages.upsert`, a `QuotedMessage`, or a `WAMessageKey`:

```python
async def reply_to_incoming(batch):
    for incoming in batch.messages:
        await client.send_message(
            incoming.key.remote_jid,
            "My reply",
            quoted=incoming,
        )
```

Quoting is not applied to newsletter messages. A received `quoted_message` can
also be passed straight back as `quoted=incoming.quoted_message`.

Events can only be sent to groups. Times use Unix seconds:

```python
import time

start_time = int(time.time()) + 3600
await client.send_message(
    "120000000000000000@g.us",
    {
        "event": {
            "name": "Community meeting",
            "description": "Monthly gathering",
            "start_time": start_time,
            "end_time": start_time + 3600,
            "location": {
                "name": "Community hall",
                "degrees_latitude": -6.2,
                "degrees_longitude": 106.8,
            },
            "extra_guests_allowed": False,
        }
    },
)
```

`event_invite` uses the Events v2 protobuf (field 122), which is different from
the classic group event above. `event_id` must come from an event already
created by WhatsApp; a random ID will not produce a valid event. PyLeys
currently only builds and sends the invite.

Product cards require catalog snapshot data and a product image.
`business_owner_jid` must be the JID of the business account that owns the
catalog:

```python
await client.send_message(
    jid,
    {
        "product": {
            "business_owner_jid": "6281234567890@s.whatsapp.net",
            "product": {
                "product_id": "sku-001",
                "title": "Example product",
                "description": "Short description",
                "currency_code": "IDR",
                "price_amount1000": 25000000,
                "product_image": Path("product.jpg"),
            },
            "catalog": {"title": "Store catalog", "description": "Featured products"},
            "body": "Product available",
        }
    },
)
```

Product fields follow the WAProto snapshot; PyLeys does not create catalog
products or verify that `product_id` is registered. WhatsApp may reject the
message when the data does not match the account catalog.

Interactive and Rich Response messages are still sent through `send_message()`:

```python
await client.send_message(
    jid,
    {
        "buttons": {
            "text": "Choose an answer",
            "buttons": [{"text": "Yes", "id": "yes"}, {"text": "No", "id": "no"}],
        }
    },
)
await client.send_message(
    jid,
    {
        "list": {
            "description": "Choose a menu",
            "button_text": "Open list",
            "sections": [
                {
                    "title": "Menu",
                    "rows": [
                        {"title": "Profile", "row_id": "profile"},
                        {"title": "Help", "row_id": "help", "description": "Bot guide"},
                    ],
                }
            ],
        }
    },
)
await client.send_message(
    jid,
    {
        "native_flow": {
            "text": "Open a page or choose an answer",
            "buttons": [
                {"name": "quick_reply", "params": {"display_text": "Continue", "id": "continue"}},
                {
                    "name": "cta_url",
                    "params": {"display_text": "Documentation", "url": "https://example.com"},
                },
            ],
        }
    },
)
await client.send_message(
    jid,
    {
        "rich_html": {
            "title": "Interactive card",
            "html": "<h2>Hello</h2><p>This is <b>rich text</b>.</p>",
        }
    },
)
```

Rich HTML uses an undocumented internal format and **may not work on some
devices or WhatsApp versions**. JavaScript is not guaranteed to run, so the
example above uses static HTML.

For protocol payloads without a dedicated helper, `raw_message` accepts a WAProto
protobuf directly:

```python
from pyleys.proto import WAProto_pb2

raw = WAProto_pb2.Message()
raw.conversation = "Direct protobuf message"
await client.send_message(jid, {"raw_message": raw})
```

Raw payloads bypass per-message-type validation; use only WAProto fields that
WhatsApp actually supports.

Button, list, and native-flow responses remain available on the
`WAMessage.message` protobuf in `messages.upsert`; `extract_message_text()`
returns common text/ID selections. Native Flow and Rich Response use internal
protocol formats that are not officially documented. Rich HTML and Rich
Response **may not work on some devices or WhatsApp versions**. `interactive`
and `carousel` are protocol-level paths; card-header media must already be in
WAProto protobuf fields.

### Message cache and deleted messages

`client.search_messages(query, chat_jid=None, limit=50)` searches cached text,
newest first. `client.find_message(chat_jid, message_id)` returns one cached
message by ID. Neither requests new history from the server; results only cover
messages that already reached the store.

The `messages.delete` event provides revoked message keys. A bot can look for a
cached copy that still exists:

```python
@client.on("messages.delete")
def on_message_deleted(update: dict[str, object]) -> None:
    for key in update.get("keys", []):
        cached = client.find_message(key.remote_jid, key.id)
        if cached:
            print("Revoked message:", cached.text)
```

This only helps with messages stored before the deletion event. The SQLite cache
keeps text summaries, not protobuf payloads or media; after a restart, deleted
messages cannot be recovered from that cache.

### WhatsApp Status/Story

Stories forwarded to the device appear in `messages.upsert`; check
`message.is_status`. This differs from `fetch_status()`, which only reads the
profile About text. To send a text or media Story, use the `status@broadcast`
JID and provide the audience explicitly:

```python
await client.send_message(
    "status@broadcast",
    {"image": Path("story.jpg"), "caption": "Hello"},
    status_jid_list=["6281234567890@s.whatsapp.net"],
)
```

`status_jid_list` is required and accepts contact JIDs. Text, image, video,
audio, and voice-note Stories are supported. To read a received Story, call
`download_message_media(message.message)`; it unwraps messages such as
view-once before downloading. `read_messages([message.key])` sends a receipt
using the Story sender's JID.


Message operation examples:

```python
key = message.key
await client.send_message(key.remote_jid, {"reaction": {"key": key, "text": "👍"}})
await client.send_message(key.remote_jid, {"edit": {"key": key, "text": "Updated"}})
await client.send_message(key.remote_jid, {"delete": key})
await client.send_message(key.remote_jid, {"pin": key, "type": 1, "time": 86400})
```

Every type accepts these common options through the mapping or as keywords:

| Option | Default | Description |
| --- | --- | --- |
| `fanout` | `True` | Send to discovered multi-device targets. |
| `include_phash` | `False` | Include participant hash when the send path supports it. |
| `wait_ack` | `False` | Wait for the server ACK. |
| `timeout_s` | `15.0` | ACK timeout. |
| `upload_timeout_s` | media-helper default | Media upload timeout. |
| `status_jid_list` | required for Stories | Audience JID list when the target is `status@broadcast`; rejected for other targets. |

Sending more than one type in one mapping, or passing an option that does not
apply, raises `ValueError` or `TypeError`. A successful result is the generated
message ID; `wait_ack=True` waits for an ACK, not for a read receipt.

## Downloading media

`download_message_media(message, validate=True, max_bytes=256 MiB, timeout_s=30, stream=False)` downloads and decrypts
`imageMessage`, `audioMessage`, `documentMessage`, `videoMessage`, and
`stickerMessage`, including media inside view-once/ephemeral wrappers. The input
may be `WAMessage.message` or a WAProto `WebMessageInfo`; the result is
plaintext bytes. Set `stream=True` to receive an `AsyncIterator[bytes]` instead.

```python
plain_bytes = await client.download_message_media(message.message)
Path("download.bin").write_bytes(plain_bytes)
```

`validate=True` checks both the encrypted media MAC and plaintext file hash when provided. Downloads are limited to 256 MiB by default; pass `max_bytes=None` to disable the limit. Only HTTP(S) URLs resolving to public addresses are accepted, including redirects. Each resolved address is pinned for its connection and every redirect is validated again. `timeout_s` controls the request timeout. Location and contact media have no file payload to download.

Set `stream=True` to consume the media in chunks. The encrypted response is
streamed into a spooled temporary file, its MAC is checked before any decrypted
chunk is yielded, and plaintext is then decrypted incrementally. The file hash
is checked when the iterator is exhausted.

```python
with open("media.bin", "wb") as output:
    stream = await client.download_message_media(message.message, stream=True)
    async for chunk in stream:
        output.write(chunk)
```

`download_message_media_stream()` remains available as an explicit streaming
method.

If a media URL has expired, `update_media_message(message, timeout_s=60.0)`
asks the primary device to re-upload it. The method waits for
`messages.media-update`, decrypts the retry response, updates the URL on the
`WAMessage`, then emits `messages.update`. `messages.media-update` can still be
observed directly to handle retry ciphertext and errors yourself.

```python
from pyleys import MediaRetryError

try:
    await client.update_media_message(message)
    media_bytes = await client.download_message_media(message.message)
except MediaRetryError as error:
    print(error.status_code, error)
```

## Groups

Group JIDs usually end in `@g.us`. Group APIs are available on `WAClient`:

| Method | Result / purpose |
| --- | --- |
| `resolve_group_name(jid)` | Fetch metadata and cache the subject locally. |
| `create_group(subject, participants)` | Create a group; returns a `BinaryNode` response. |
| `leave_group(jid)` | Leave the group. |
| `update_group_subject(jid, subject)` | Change the subject. |
| `update_group_participants(jid, participants, action)` | `action`: `add`, `remove`, `promote`, `demote`; returns a response node. |
| `group_invite_code(jid)` | Read the invite code or `None`. |
| `revoke_group_invite(jid)` | Replace the invite code. |
| `accept_group_invite(code)` | Join through an invite code. |
| `update_group_description(jid, description)` | Change the description; `None` clears it. |
| `update_group_member_add_mode(jid, mode)` | `admin_add` or `all_member_add`. |
| `update_group_join_approval_mode(jid, enabled)` | Enable/disable admin approval. |
| `update_group_setting(jid, setting)` | `announcement`/`not_announcement` controls who may send; `locked`/`unlocked` controls who may edit group info. |
| `fetch_all_groups()` | Fetch metadata for every joined group, keyed by JID. |
| `group_join_requests(jid)` | Fetch join requests waiting for admin approval. |
| `update_group_join_requests(jid, participants, action)` | Approve or reject join requests. |

Member changes, invite management, and admin actions remain limited by roles and
WhatsApp server rules.

## Communities

A Community is a WhatsApp feature made up of a community and linked groups.
`CommunityMetadata`, `CommunityGroups`, `CommunityGroup`, and
`CommunityParticipant` are PyLeys parsed result types.

| Method | Purpose |
| --- | --- |
| `community_metadata(jid)` | Read community/subgroup metadata. |
| `create_community(subject, description="")` | Create a community and its general chat. |
| `create_community_group(subject, participants, community_jid)` | Create a linked subgroup. |
| `leave_community(jid)` | Leave the community. |
| `update_community_subject(jid, subject)` | Change the subject. |
| `update_community_description(jid, description)` | Change the description; `None` clears it. |
| `link_community_group(group_jid, community_jid)` | Link a subgroup. |
| `unlink_community_group(group_jid, community_jid)` | Unlink a subgroup. |
| `fetch_community_groups(jid)` | Read the linked-group list. |
| `fetch_all_communities()` | Fetch metadata for every joined community. |
| `update_community_participants(jid, participants, action)` | Add, remove, promote, or demote; returns per-participant status. |
| `community_invite_code(jid)` | Read the invite code. |
| `revoke_community_invite(jid)` | Replace the invite code. |
| `accept_community_invite(code)` | Join through a code. |
| `community_invite_info(code)` | Read metadata from an invite code. |

Admin/owner permissions are verified by the server. Community API results are
best-effort across WhatsApp protocol variations.

## Newsletters and Business

Newsletters/channels use WhatsApp's `w:mex` endpoints for metadata and
subscriptions, while posts are sent as plaintext protobufs to `@newsletter`
JIDs. Metadata is returned as `NewsletterMetadata`;
`newsletter_fetch_messages()` still returns `BinaryNode` values so protocol
fields that are not modeled remain available.

| Method | Purpose |
| --- | --- |
| `newsletter_create(name, description=None)` | Create a newsletter. |
| `newsletter_metadata(key, lookup_type="jid")` | Fetch metadata by JID or invite code. |
| `newsletter_follow(jid)` / `newsletter_unfollow(jid)` | Follow or unfollow. |
| `newsletter_mute(jid)` / `newsletter_unmute(jid)` | Mute or unmute the newsletter. |
| `newsletter_update(jid, name=..., description=..., picture=...)` | Update the name, description, or base64 picture. |
| `newsletter_update_picture(jid, image)` / `newsletter_remove_picture(jid)` | Set/remove the channel picture. Pass prepared image bytes or `Path`; PyLeys does not resize it. |
| `newsletter_subscribers(jid)` / `newsletter_admin_count(jid)` | Fetch subscriber/admin counts. |
| `newsletter_fetch_messages(jid, count=20, since=None, after=None)` | Fetch post updates as protocol nodes. |
| `subscribe_newsletter_updates(jid)` | Enable live updates and return the server duration. |
| `newsletter_react_message(jid, server_id, reaction=None)` | Add or remove a post reaction. |
| `newsletter_change_owner(jid, new_owner_jid)`, `newsletter_demote(jid, user_jid)`, `newsletter_delete(jid)` | Manage owner/admin or delete the newsletter; account roles remain server-controlled. |
| `get_business_profile(jid)` / `update_business_profile(...)` | Read or update basic Business profile fields. |
| `get_catalog(jid=None, limit=10, cursor=None)`, `get_collections(jid=None, limit=51)` | Fetch catalog/collections as `BinaryNode`. |
| `get_order_details(order_id, token_base64)` | Fetch order details as `BinaryNode`. |
| `delete_products(product_ids)` | Delete products and return the server-reported count. |

Text or media posts use the single `send_message()` API with the channel JID,
for example `await client.send_message("123456789@newsletter", {"text": "Announcement"})`.
Newsletters send a `plaintext` envelope; messages do not use per-recipient
Signal encryption like normal chats.

```python
await client.send_message("123456789@newsletter", {"text": "New announcement"})
await client.send_message(
    "123456789@newsletter", {"image": Path("poster.jpg"), "caption": "Full details"}
)
```

Image, audio, voice-note, video, document, and sticker posts upload raw media
through the newsletter media endpoint. View-once and product posts are not
supported. For your own post, `wait_ack=True` may emit `messages.update` with a
`WAMessageKey.server_id`; edits and deletes use that key:

```python
key = WAMessageKey(
    remote_jid="123456789@newsletter", id=message_id, from_me=True, server_id=server_id
)
await client.send_message(key.remote_jid, {"edit": {"key": key, "text": "Corrected announcement"}})
await client.send_message(key.remote_jid, {"delete": key})
```

Channel deletion requires the server ID. Edits and deletes apply only to your
own posts; local storage is not rewritten by these channel mutations.

Channel listeners use `client.on()` like other events: `newsletter.reaction`,
`newsletter.view`, `newsletter-participants.update`,
`newsletter-settings.update`, and `messages.upsert` for new posts.

App-state chat operations mirror Baileys for common actions:
`archive_chat(jid, archived=True, messages=None)`,
`mute_chat(jid, mute_until_ms=0)`, `pin_chat(jid, pinned=True)`,
`star_message(jid, message_id, from_me=..., starred=True)`,
`mark_chat_read(jid, messages, read=True)`, `clear_chat(jid, messages)`,
`delete_chat(jid, messages)`, `delete_message_for_me(message)`,
`update_disable_link_previews_privacy(disabled)`, quick reply operations, and
label operations. Pass message ranges newest-to-oldest, matching Baileys. These
operations require a valid app-state sync key from a paired account.

`w:mex` queries use the operation IDs currently used by Baileys. WhatsApp may
change IDs or response shapes, so newsletter support must be re-verified when
the protocol changes. Product creation/editing and Business catalog cover-photo
uploads are not available.

## Profiles, status, receipts, and presence

| Method | Description |
| --- | --- |
| `get_contact(jid)` | Read the local contact cache or `None`. |
| `get_display_name(jid)` | Best name from the history/push-name cache; groups use the cached subject. |
| `profile_picture_url(jid, picture_type="preview")` | Fetch the profile picture URL or `None`; `picture_type` may be `preview` or `image`. |
| `fetch_status(*jids)` | Mapping of JID to about/status; `None` unavailable, `""` hidden/blocked, non-empty string is the status value. |
| `set_status(status)` | Change the account's own About text. |
| `send_receipt(jid, message_id, receipt_type="read")` | Send a `read`, `read-self`, or `played` receipt; optional group participant. |
| `read_messages(messages)` | Mark a list of `WAMessageKey` values as read. |
| `set_presence(available=True)` | Set presence to available/unavailable. |
| `send_chatstate(jid, state)` | Send `composing`, `paused`, or `recording`. |
| `set_typing(jid, typing=True)` | Typing helper; `False` sends paused. |
| `set_recording(jid, recording=True)` | Recording helper; `False` sends paused. |
| `fetch_privacy_settings()` | Fetch privacy settings keyed by WhatsApp category. |
| `update_privacy_setting(name, value)` | Change `messages`, `calladd`, `last`, `online`, `profile`, `status`, `readreceipts`, or `groupadd`. |
| `update_messages_privacy(value)` | Change the `messages` privacy category. |
| `update_call_privacy(value)` | Change the `calladd` privacy category. |
| `update_last_seen_privacy(value)` | Change the `last` privacy category. |
| `update_online_privacy(value)` | Change the `online` privacy category. |
| `update_profile_picture_privacy(value)` | Change the `profile` privacy category. |
| `update_status_privacy(value)` | Change the `status` privacy category. |
| `update_read_receipts_privacy(value)` | Change the `readreceipts` privacy category. |
| `update_groups_add_privacy(value)` | Change the `groupadd` privacy category. |
| `fetch_blocklist()` / `update_block_status(jid, action)` | Read the blocklist, or block/unblock a contact whose PN/LID mapping is known. |
| `update_default_disappearing_mode(duration_s)` | Set the default disappearing-message duration; `0` disables it. |

Contact metadata and status depend partly on information available from the
server and local sync.

## History and app state

- `resync_app_state(collections=None, ...)` requests app-state collection sync and updates the local model on a best-effort basis.
- `request_chat_history(chat_jid, count=50)` requests history for one chat. It needs a locally stored message anchor.
- `request_full_history_sync()` is intentionally disabled and raises `RuntimeError`; use normal sync or an anchored per-chat request.

The default auth-folder cache stores chat/contact metadata and message text
summaries. It does not store downloaded media or raw protobufs.

## Calls

The available Call API is limited:

- `create_call_link(media, start_time=None, timeout_s=60.0)` creates an audio/video link and returns a token or `None`.
- `reject_call(call_id_or_offer, call_from=None, call_creator=None, timeout_s=60.0)` rejects an incoming call offer. The first argument may be a `BinaryNode` from `stanza.call`, so the original ID and creator are used directly.

PyLeys sends the protocol ACK/offer receipt for incoming call stanzas. There is
no API for starting direct calls or negotiating WebRTC audio/video.

```python
async def on_call(stanza: BinaryNode) -> None:
    await client.reject_call(stanza)


client.on("stanza.call", on_call)
```

## Public data types

Main types exported from `pyleys`:

| Type | Description |
| --- | --- |
| `WAClient` | High-level client for events, messages, groups, profiles, and sync. |
| `SocketConfig`, `ClientConfig` | Socket and client configuration. |
| `BrowserIdentity`, `Browsers` | Legacy browser/platform tuples and helpers. |
| `DeviceIdentity`, `Devices` | Typed desktop, app, and browser profiles. |
| `MessageContent`, `SendOptions` | TypedDict for the `send_message()` payload and options. |
| `ButtonsSpec`, `CarouselSpec`, `ListSpec`, `NativeFlowSpec`, `TemplateButtonsSpec`, `RichHtmlSpec`, `RichResponseSpec` | Interactive and Rich Response payload shapes. |
| `MessageUpsert`, `WAMessage`, `WAMessageKey` | Message models and identity. |
| `DecryptedMessage`, `EventHandler`, `EventError` | Event payloads, handler typing, and listener failure data. |
| `ConnectionUpdate` | Connection/pairing changes. |
| `GroupMetadata`, `GroupParticipant` | Group metadata. |
| `CommunityMetadata`, `CommunityGroups`, `CommunityGroup`, `CommunityParticipant` | Community metadata. |
| `ChatInfo`, `ContactInfo`, `MessageInfo`, `SQLiteStore` | Local cache. |
| `AuthenticationState`, `AuthStatePersistence`, `MultiFileAuthState`, `SingleFileAuthState`, `SQLiteAuthState` | Auth and session persistence. |
| `MediaUpload`, `MediaConnInfo`, `MediaHost` | Media upload results and connection metadata. |
| `BinaryNode` | Protocol node for call events or low-level socket access. |
| `PyLeysError` | Library base exception. |
| `PairingRequestError` | Pairing IQ rejection with server `code`, `text`, `backoff`, and conservative `category` fields. |

Lower-level credential and auth helpers live in `pyleys.auth`; generated
protobuf bindings live in `pyleys.proto.WAProto_pb2`.

### Payload and metadata fields

| Type | Fields |
| --- | --- |
| `ConnectionUpdate` | `connection: "connecting" \| "open" \| "close" \| None`, `qr: str \| None`, `is_new_login: bool \| None` (`pair-success` stanza, not final UI confirmation), `last_disconnect: Exception \| None`. Only changed fields may be populated in an update. |
| `GroupParticipant` | `id`, `phone_number`, `lid`, `admin` (fields other than `id` may be `None`). |
| `GroupMetadata` | `id`, `subject`, `description`, `description_id`, `addressing_mode` (`"lid"` or `"pn"`), `ephemeral_duration`, `member_add_mode`, `join_approval_mode`, `announce`, `restrict`, `participants`. |
| `CommunityParticipant` | `id`, `admin`. |
| `CommunityMetadata` | `id`, `subject`, `description`, `description_id`, `linked_parent`, `general_chat_jid`, `is_community`, `is_announcement`, `participants`. Optional values may be `None`; `participants` defaults to an empty list. |
| `CommunityGroup` | `id`, `subject`, `creation`, `owner`, `size`; metadata other than `id` and `subject` may be `None`. |
| `CommunityGroups` | `community_jid`, `is_community`, `linked_groups`. |
| `ChatInfo` | `jid`, `name`, `pn_jid`, `lid_jid`. |
| `ContactInfo` | `jid`, `name`, `notify`, `display_name`, `verified_name`, `pn_jid`, `lid_jid`, `img_url`, `status`. `display_name` prefers the saved contact alias in `name`, then the push name in `notify`. |
| `NewsletterMetadata` | `id`, `name`, `description`, `invite`, `creation_time`, `subscribers`, `verification`, `mute_state`, `picture`. |
| `NewsletterPicture` | `id`, `direct_path`. |
| `MessageInfo` | `id`, `chat_jid`, `sender_jid`, `timestamp_s`, `text`, `from_me`, `raw`. `raw` may contain a protobuf when available. |

`MessageContent` is a union of `TypedDict` shapes: exactly one message-type key
is required, while option fields apply only to the matching type. `SendOptions`
contains optional options only; editors and type checkers validate field names
and types through `py.typed`. The `association` option accepts
`{"type": "MEDIA_ALBUM", "parent": message_or_key, "message_index": 0}` to
populate `MessageContextInfo.messageAssociation`. The "HD" shorthand selects
the image or video dual-upload enum for a regular image or non-GIF video; it
does not create a second upload by itself.

### `WAClient` method summary

| Group | Public methods |
| --- | --- |
| Connection | `connect()`, `request_pairing_code(phone_number, *, safety=False) -> str | None`, `disconnect()`, `destroy()` |
| Events | `on(event, listener)`, `once(event, listener)`, `off(event, listener)`, `remove_all_listeners(event=None)`, `wait_for(event, *, predicate=None, timeout_s=None)`, `iter_messages()` |
| Event buffering | `buffer()`, `await flush() -> bool`, `process(handler) -> remover`, `create_buffered_function(work) -> wrapper` |
| Contacts and groups | `get_contact(jid)`, `get_display_name(jid)`, `resolve_group_name(jid)` |
| Group operations | `create_group(subject, participants)`, `fetch_all_groups()`, `group_join_requests(jid)`, `update_group_join_requests(jid, participants, action)`, `leave_group(jid)`, `update_group_subject(jid, subject)`, `update_group_participants(jid, participants, action)`, `group_invite_code(jid)`, `revoke_group_invite(jid)`, `accept_group_invite(code)` |
| Community operations | `community_metadata(jid)`, `fetch_all_communities()`, `create_community(subject, description="")`, `create_community_group(subject, participants, community_jid)`, `leave_community(jid)`, `update_community_subject(jid, subject)`, `update_community_description(jid, description)`, `link_community_group(group_jid, community_jid)`, `unlink_community_group(group_jid, community_jid)`, `fetch_community_groups(jid)`, `update_community_participants(jid, participants, action)`, `community_invite_code(jid)`, `revoke_community_invite(jid)`, `accept_community_invite(code)`, `community_invite_info(code)` |
| Newsletters and business | `newsletter_create(name, description=None)`, `newsletter_metadata(key, lookup_type="jid")`, `newsletter_follow(jid)`, `newsletter_unfollow(jid)`, `newsletter_mute(jid)`, `newsletter_unmute(jid)`, `newsletter_update(jid, **updates)`, `newsletter_update_picture(jid, image)`, `newsletter_remove_picture(jid)`, `newsletter_fetch_messages(jid, ...)`, `subscribe_newsletter_updates(jid)`, `newsletter_react_message(jid, server_id, reaction=None)`, `get_business_profile(jid)`, `update_business_profile(...)`, `get_catalog(jid, ...)`, `get_collections(jid, ...)`, `get_order_details(order_id, token_base64)`, `delete_products(product_ids)` |
| Messages and media | `send_message(jid, content, **send_options) -> str`, `download_message_media(msg, *, stream=False) -> bytes | AsyncIterator[bytes]`, `download_message_media_stream(msg, ...) -> AsyncIterator[bytes]`, `update_media_message(message, *, timeout_s=60.0) -> WAMessage` |
| Profiles and receipts | `profile_picture_url(jid, *, picture_type="preview", timeout_s=20.0, update_store=True)`, `fetch_status(*jids, timeout_s=20.0, update_store=True)`, `set_status(status, *, timeout_s=20.0)`, `send_receipt(jid, message_id, *, participant=None, receipt_type="read")`, `read_messages(messages)`, `fetch_privacy_settings()`, `update_privacy_setting(name, value)`, `update_messages_privacy(value)`, `update_call_privacy(value)`, `update_last_seen_privacy(value)`, `update_online_privacy(value)`, `update_profile_picture_privacy(value)`, `update_status_privacy(value)`, `update_read_receipts_privacy(value)`, `update_groups_add_privacy(value)`, `fetch_blocklist()`, `update_block_status(jid, action)`, `update_default_disappearing_mode(duration_s)` |
| Presence | `set_presence(available=True)`, `send_chatstate(jid, state)`, `set_typing(jid, typing=True)`, `set_recording(jid, recording=True)` |
| Chat settings | `archive_chat(jid, archived=True, *, messages=None)`, `mute_chat(jid, mute_until_ms=0)`, `pin_chat(jid, pinned=True)`, `star_message(jid, message_id, *, from_me, starred=True)`, `mark_chat_read(jid, messages, *, read=True)`, `clear_chat(jid, messages)`, `delete_chat(jid, messages)`, `delete_message_for_me(message, *, delete_media=False)`, `update_disable_link_previews_privacy(disabled)`, `add_or_edit_quick_reply(shortcut, message, *, timestamp=None)`, `remove_quick_reply(timestamp)`, `update_label(...)`, `set_chat_label(jid, label_id, labeled=True)`, `set_message_label(jid, message_id, label_id, labeled=True)` |
| Sync | `request_full_history_sync()`, `request_chat_history(chat_jid, *, count=50)`, `resync_app_state(*, collections=None, validate_macs=True, fallback_on_mac_mismatch=True, timeout_s=60.0, max_attempts=6)` |
| Calls | `create_call_link(media, *, start_time=None, timeout_s=60.0)`, `reject_call(call_id, call_from=None, *, call_creator=None, timeout_s=60.0)` |

Async methods must be awaited; `iter_messages()` returns an async iterator.
`request_full_history_sync()` remains listed to document the API limitation and
currently always rejects with `RuntimeError`.

## Errors

Specific exceptions live in `pyleys.exceptions`:

| Exception | Meaning |
| --- | --- |
| `PyLeysError` | Base error. |
| `ConnectionError` | Base for connection and transport failures. |
| `TransportError`, `HandshakeError` | WebSocket transport or Noise/login handshake failure. |
| `QueryTimeoutError`, `QueryConflictError` | A query timeout (status 408) or reuse of an in-flight ID (status 409); both inherit `QueryError`. |
| `ProtocolError`, `DecodeError`, `EncodeError` | Protocol and binary-node decode/encode failures. |
| `AuthError`, `AuthFileCorruptError` | Auth load/save failure; corrupt auth JSON has a dedicated subtype. Existing auth files are backed up as `.bak` when rewritten. |
| `MessageError`, `SendRejectedError` | Message failure; server rejection exposes `code` and `ack_attrs`. |
| `MediaError`, `MediaUploadError`, `MediaDownloadError`, `MediaRetryError`, `MediaConversionError` | Media upload, download/decrypt, retry, or FFmpeg conversion failure. |
| `SignalError`, `AppStateError` | Signal or app-state processing failure; both inherit `PyLeysError`. |

Payload validation can also raise `TypeError` or `ValueError` before a request is sent.

## Low-level API

`client.socket` exposes `WASocket` for low-level protocol needs, including
`send_node()`, `query()`, `group_metadata()`, `get_usync_devices()`,
`refresh_media_conn()`, and `is_open`. This API uses `BinaryNode` and is closer
to the wire protocol; most applications should use `WAClient` methods.

This document describes the currently exported API. Unstable wire-protocol
details may change without cross-version compatibility.
